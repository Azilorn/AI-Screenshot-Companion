"""Sketches on disk, and what server.py and companion.py share. docs/design.md is the contract.

This is the only code that reads or writes the data folder. It also makes the pictures of the
project chosen in settings.json: with the command in its companion-screens.json, or in Godot.
"""

import contextlib
import ctypes
import hashlib
import json
import os
import re
import secrets
import shutil
import stat
import struct
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

sys.dont_write_bytecode = True

FROZEN = bool(getattr(sys, "frozen", False))  # the installed program
SOURCE = Path(__file__).resolve().parent  # in the installed program, _internal
NAME = "AI-Screenshot-Companion"  # the program; one saved drawing is "a sketch"
# How messages name the commands. Installed, the command program is not on PATH.
COMMAND = (f'"{Path(sys.executable).with_name("ai-screenshot-companion-cli.exe")}"' if FROZEN
           else "python companion.py")
# build.py --test marks its program, which then never uses the real data or port by default.
TEST = FROZEN and (SOURCE / "test-variant").is_file()
DATA_NAME = f"{NAME} Test Files" if TEST else f"{NAME} Files"
OLD_DATA_NAME = "Sketch Test Files" if TEST else "Sketch Files"  # before version 1.2.0
try:
    VERSION = (SOURCE / "VERSION").read_text(encoding="utf-8").strip()
except OSError:
    VERSION = "unknown"
SETTINGS = ("project", "godot")
NO_PROJECT = ("No project folder is chosen. Choose one in Settings, or run: "
              f"{COMMAND} settings --project PATH")
# What the program itself makes in the data folder, and so all that remove-data takes away.
OWN_FOLDERS = ("sketches", "listeners", "webview")
_OWN = r"(app-\d{1,5}\.json|window\.json|app\.log|settings\.json|approvals\.json)"
OWN_FILES = re.compile(rf"{_OWN}|\.{_OWN}\.[0-9a-f]{{8}}\.tmp")
DEFAULT_PORT = 8797 if TEST else 8766
# Seconds Setup and the uninstaller wait for a data folder in use. The web view was measured to hold
# it for over 9 seconds after its window closed.
LOCK_WAIT = 60
PROBE = ".sketch-probe"  # what an item is called while remove-data tries whether it is free
# Recycle, without any question or window; FOFX_RECYCLEONDELETE and FOFX_EARLYFAILURE.
RECYCLE_FLAGS = 0x40 | 0x10 | 0x4 | 0x400 | 0x80000 | 0x100000
MAX_BYTES = 32 * 1024 * 1024
MAX_PINS = 200  # on one sent page
MAX_PIN_VALUE = 100000
STALE_SECONDS = 5.0
RENDER_SECONDS = 180
READ_SECONDS = 3.0  # how long a send waits for its listener to read it
TAIL = 20
TAIL_BYTES = 64 * 1024  # of a program's output, the most that is read back
MOST_LOG_BYTES = 50 * 1024 * 1024  # a program that writes more is stopped
BLANK_SIZE = (1280, 720)
SHOT_SIZES = ("1280x720", "1920x1080", "2560x1440", "3840x2160")  # the first is the default
LOG_BYTES = 100 * 1024
NOTE_CHARS = 20000  # the most a screenshot's note may hold
MOST_CAPTURES = 4  # that an AI may ask for in one sketch
SCREENS_FILE = "companion-screens.json"  # in a project folder: its screens and what draws them
SCREENS_FILE_BYTES = 256 * 1024
MOST_SCREENS = 500
MOST_ARGUMENTS = 40
ARGUMENT_CHARS = 2000
COMMAND_SECONDS = 60  # for one screen, unless the file says otherwise
MOST_COMMAND_SECONDS = 600
SCREEN_NAME = re.compile(r"[A-Za-z0-9_-]{1,60}")
PLACEHOLDER = re.compile(r"\{([A-Za-z_]+)\}")
PLACEHOLDERS = ("name", "out", "width", "height", "project")
# What cmd.exe reads as something other than text, in or out of quotes, as it may read a batch
# file's arguments more than once.
CMD_UNSAFE = frozenset('&|<>^%!"()\r\n\0')
PROGRAM_TYPES = (".com", ".exe", ".bat", ".cmd")
ID = re.compile(r"[a-z0-9-]{1,40}")
IMAGE = re.compile(r"[0-9a-f]{16}\.(png|jpg|webp)")
IMAGE_TYPES = {"png": "image/png", "jpg": "image/jpeg", "webp": "image/webp"}


class StoreError(Exception):
    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def port() -> int:
    text = os.environ.get("PORT") or str(DEFAULT_PORT)
    if not text.isdecimal() or int(text) > 65535:
        raise StoreError(f"PORT must be a number from 0 to 65535, not '{text}'")
    return int(text)


def check_id(value: object) -> str:
    if not isinstance(value, str) or not ID.fullmatch(value):
        raise StoreError("Not a valid ID")
    return value


def check_image_name(value: object) -> str:
    if not isinstance(value, str) or not IMAGE.fullmatch(value):
        raise StoreError("Not a valid image name")
    return value


def check_pins(value: object) -> list[dict]:
    """The numbered pins of a sent page: where each number is, and where its arrow points."""
    if not isinstance(value, list) or len(value) > MAX_PINS:
        raise StoreError(f"Page 'pins' must be a list of at most {MAX_PINS}")
    for pin in value:
        keys = {"number", "x", "y"}
        if isinstance(pin, dict) and ("x2" in pin or "y2" in pin):
            keys |= {"x2", "y2"}
        if not (isinstance(pin, dict) and set(pin) == keys
                and all(type(pin[k]) is int and abs(pin[k]) <= MAX_PIN_VALUE for k in keys)):
            raise StoreError("A pin needs whole numbers 'number', 'x' and 'y', and may add 'x2' and 'y2'")
    return value


def check_note(value: object) -> str:
    if not isinstance(value, str) or len(value) > NOTE_CHARS:
        raise StoreError(f"'note' must be text of at most {NOTE_CHARS} characters")
    return value


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _retry(action):
    """Windows refuses to open or replace a file for the moment someone else holds it."""
    for _ in range(40):
        try:
            return action()
        except PermissionError:
            time.sleep(0.025)
    return action()


def _write(path: Path, data: bytes) -> None:
    temporary = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    try:
        temporary.write_bytes(data)
        _retry(lambda: os.replace(temporary, path))
    finally:
        temporary.unlink(missing_ok=True)


def _write_json(path: Path, data: object) -> None:
    # ASCII output also copes with stray characters from a browser.
    _write(path, json.dumps(data, indent=1).encode("ascii"))


def _read_json(path: Path) -> dict:
    return json.loads(_retry(path.read_bytes).decode("utf-8"))


def _read_object(path: Path) -> dict:
    """A JSON object from the file, or {} if there is none to be had from it."""
    try:
        found = _read_json(path)
    except (OSError, ValueError, RecursionError):
        return {}
    return found if isinstance(found, dict) else {}


def image_kind(data: bytes) -> str:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    raise StoreError("Not a PNG, JPEG or WebP picture")


def image_size(data: bytes) -> tuple[int, int]:
    """Width and height from the file's header."""
    kind = image_kind(data)
    width = height = 0
    try:
        if kind == "png":
            width, height = struct.unpack(">II", data[16:24])
        elif kind == "jpg":
            at = 2
            while at + 9 <= len(data) and data[at] == 0xFF:
                marker = data[at + 1]
                if marker == 0xFF:
                    at += 1
                elif marker == 0x01 or 0xD0 <= marker <= 0xD9:
                    at += 2
                elif 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
                    height, width = struct.unpack(">HH", data[at + 5:at + 9])
                    break
                else:
                    at += 2 + struct.unpack(">H", data[at + 2:at + 4])[0]
        elif data[12:16] == b"VP8 ":
            width, height = (value & 0x3FFF for value in struct.unpack("<HH", data[26:30]))
        elif data[12:16] == b"VP8L":
            bits = struct.unpack("<I", data[21:25])[0]
            width, height = (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
        elif data[12:16] == b"VP8X" and len(data) >= 30:
            width = int.from_bytes(data[24:27], "little") + 1
            height = int.from_bytes(data[27:30], "little") + 1
    except struct.error:
        pass
    if width < 1 or height < 1:
        raise StoreError("Cannot read the picture's size")
    return width, height


def _known_folder(a: int, b: int, c: int, d: bytes) -> Path:
    """A Windows known folder, which the user or OneDrive may have moved."""
    class Guid(ctypes.Structure):
        _fields_ = [("a", ctypes.c_uint32), ("b", ctypes.c_uint16), ("c", ctypes.c_uint16),
                    ("d", ctypes.c_ubyte * 8)]

    folder = Guid(a, b, c, (ctypes.c_ubyte * 8)(*d))
    found = ctypes.c_wchar_p()
    if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(folder), 0, None, ctypes.byref(found)):
        raise StoreError("Windows did not say where the Documents folder is", 500)
    try:
        return Path(found.value)
    finally:
        ctypes.windll.ole32.CoTaskMemFree(found)


def documents() -> Path:
    if os.name == "nt":
        return _known_folder(0xFDD39AD0, 0x238F, 0x46AF, bytes.fromhex("ADB46C85480369C7"))
    folder = Path.home() / "Documents"
    return folder if folder.is_dir() else Path.home()


def data_folder() -> Path:
    given = os.environ.get("ASC_HOME")
    if given and not Path(given).is_absolute():
        raise StoreError(f"ASC_HOME must be a full path, such as C:\\Sketches, not '{given}'")
    return Path(given) if given else documents() / DATA_NAME


def _rename_once_free(source: Path, target: Path, seconds: float) -> None:
    """Renames, waiting while something holds the item open, then gives up with PermissionError.
    A web view takes a moment to let go after its window closes."""
    deadline = time.monotonic() + seconds
    while True:
        try:
            os.rename(source, target)
            return
        except PermissionError:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.2)


def _app_ports(folder: Path) -> list[int]:
    """The ports a window has written its state for in the folder."""
    found = (re.fullmatch(r"app-(\d{1,5})\.json", path.name) for path in folder.glob("app-*.json"))
    return sorted(int(match.group(1)) for match in found if match)


def _is_sketch_data(folder: Path) -> bool:
    """Whether Sketch made this folder, and not someone who only named theirs the same. It holds a
    sketch, or Sketch's settings beside a file of its window. Nothing is changed in finding out."""
    if any(folder.glob("sketches/*/sketch.json")):
        return True
    found = _read_object(folder / "settings.json")
    return (bool(found) and found.keys() <= set(SETTINGS)
            and ((folder / "window.json").is_file() or bool(_app_ports(folder))))


def stranded_data() -> Path | None:
    """Sketch's data in SKETCH_HOME while ASC_HOME is not set, which is not moved and which the
    installed program therefore does not use. Else None."""
    given = os.environ.get("SKETCH_HOME")
    if not FROZEN or not given or os.environ.get("ASC_HOME"):
        return None
    old = Path(given)
    return old if old.is_absolute() and _is_sketch_data(old) else None


def move_old_data(seconds: float = 10) -> Path | None:
    """Gives the data folder of Sketch, as the program was called, its new name. One rename of
    the whole folder: nothing is ever copied, merged or deleted. Raises if it cannot be done, so
    that the new folder is not made and the old work left behind. Answers the old folder if it
    was left alone because both exist, else None. A folder Sketch did not make is not touched.

    Only the installed program does this. The folders are the ones in Documents, or those in
    SKETCH_HOME and ASC_HOME if both are set; with only one set, nothing is moved."""
    old, new = os.environ.get("SKETCH_HOME"), os.environ.get("ASC_HOME")
    if not FROZEN or bool(old) != bool(new):
        return None
    new = data_folder()
    old = Path(old) if old else documents() / OLD_DATA_NAME
    if not old.is_absolute() or not _is_sketch_data(old):
        return None
    if os.path.lexists(new):
        return None if new.is_dir() and os.path.samefile(old, new) else old
    try:
        _rename_once_free(old, new, seconds)
    except OSError as problem:
        if not old.is_dir() and new.is_dir():
            return None  # another start moved it just now
        raise StoreError(f"Your sketches could not be moved, so they are still here:\n{old}\n\n"
                         f"They belong here now:\n{new}\n\nClose whatever is using the old folder, "
                         f"such as Sketch, and try again.\n\n({problem.strerror})", 409) from None
    return None


def project_config(project: Path) -> dict | None:
    """The checked contents of the folder's companion-screens.json, or None if it has none."""
    path = Path(project) / SCREENS_FILE
    if not os.path.lexists(path):
        return None

    def bad(why: str) -> StoreError:
        return StoreError(f"{path}: {why}")

    try:
        with open(path, "rb") as file:
            data = file.read(SCREENS_FILE_BYTES + 1)
    except OSError as problem:
        raise bad(f"cannot be read ({problem.strerror})") from None
    if len(data) > SCREENS_FILE_BYTES:
        raise bad("is larger than 256 KB")
    try:
        found = json.loads(data.decode("utf-8-sig"))
    except (ValueError, RecursionError) as problem:
        raise bad(f"is not valid JSON ({problem})") from None
    if not isinstance(found, dict):
        raise bad("must hold a JSON object")
    if unknown := sorted(found.keys() - {"screens", "command", "seconds"}):
        raise bad(f"has an unknown key '{unknown[0][:40]}'. It may hold 'screens', 'command' and 'seconds'")
    screens, command = found.get("screens"), found.get("command")
    seconds = found.get("seconds", COMMAND_SECONDS)
    if not isinstance(screens, list) or not 1 <= len(screens) <= MOST_SCREENS:
        raise bad(f"'screens' must be a list of 1 to {MOST_SCREENS} names")
    for name in screens:
        if not isinstance(name, str) or not SCREEN_NAME.fullmatch(name):
            raise bad(f"'{str(name)[:70]}' is not a screen name: use up to 60 letters, digits, _ and -")
    if len(set(screens)) != len(screens):
        raise bad("'screens' names one screen twice")
    if not isinstance(command, list) or not 1 <= len(command) <= MOST_ARGUMENTS:
        raise bad(f"'command' must be a list of 1 to {MOST_ARGUMENTS} texts, the program first")
    for part in command:
        # Printable only, so that what the approval shows is what runs.
        if not isinstance(part, str) or len(part) > ARGUMENT_CHARS or not part.isprintable():
            raise bad(f"each part of 'command' must be one line of at most {ARGUMENT_CHARS} "
                      "printable characters")
        if unknown := [word for word in PLACEHOLDER.findall(part) if word not in PLACEHOLDERS]:
            raise bad(f"'command' has an unknown placeholder {{{unknown[0][:40]}}}")
    if not command[0].strip() or set(PLACEHOLDER.findall(command[0])) - {"project"}:
        raise bad("'command' must start with a program; only {project} may be used in it")
    if not any("{out}" in part for part in command[1:]):
        raise bad("'command' must say where to write the picture, with {out}")
    if type(seconds) is not int or not 1 <= seconds <= MOST_COMMAND_SECONDS:
        raise bad(f"'seconds' must be a whole number from 1 to {MOST_COMMAND_SECONDS}")
    return {"screens": screens, "command": command, "seconds": seconds}


def project_kind(project: Path) -> str | None:
    """'file' for a companion-screens.json, which comes first; 'godot'; else None."""
    if os.path.lexists(Path(project) / SCREENS_FILE):
        return "file"
    return "godot" if (Path(project) / "project.godot").is_file() else None


def screen_names(project: Path) -> list[str]:
    """The screens of a project: those its companion-screens.json names, else those its
    tools/screenshots.gd can draw, read from its SCREENS array."""
    if config := project_config(project):
        return config["screens"]
    try:
        text = (Path(project) / "tools" / "screenshots.gd").read_text(encoding="utf-8")
    except (OSError, ValueError):
        raise StoreError(f"This project has no readable tools/screenshots.gd, which {NAME} uses "
                         f"to draw its screens: {project}") from None
    found = re.search(r"const SCREENS\b[^=]*=\s*\[(.*?)\]", text, re.DOTALL)
    if not found:
        raise StoreError(f"No SCREENS array in tools/screenshots.gd of {project}")
    return re.findall(r'"([a-z0-9_]+)"', found.group(1))


def check_project(value: str) -> Path:
    folder = Path(value)
    if not project_kind(folder):
        raise StoreError(f"Not a folder {NAME} can draw screens from (it has no {SCREENS_FILE} and "
                         f"no project.godot): {folder}")
    screen_names(folder)
    return folder.resolve()


def check_godot(value: str) -> Path:
    program = Path(value)
    # A .bat or .cmd would be run through a shell.
    if not program.is_file() or (os.name == "nt" and program.suffix.lower() != ".exe"):
        raise StoreError(f"Not a program {NAME} can run as Godot: {program}")
    return program.resolve()


def check_screens(names: object, project: Path) -> list[str]:
    """The names without repeats, once every one is known."""
    if not isinstance(names, list) or not names:
        raise StoreError("'screens' must be a list of screen names")
    known = screen_names(project)
    for name in names:
        if name not in known:
            raise StoreError(f"Unknown screen '{str(name)[:40]}'")
    return list(dict.fromkeys(names))


def check_size(value: object) -> str:
    if value not in SHOT_SIZES:
        raise StoreError("'size' must be one of " + ", ".join(SHOT_SIZES))
    return value


def kill_tree(process: subprocess.Popen) -> None:
    """Ends a render's program and what it started: Godot's console exe runs a second process."""
    if os.name == "nt" and process.poll() is None:
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(process.pid)],
                       stdin=subprocess.DEVNULL, capture_output=True,
                       creationflags=subprocess.CREATE_NO_WINDOW)
    process.kill()


def not_approved(project: Path) -> StoreError:
    return StoreError(
        f"The command in {SCREENS_FILE} of {project} is not approved, so it was not run. Approve it "
        f"in the {NAME} window: choose that folder in Settings, then press Add picture, tick a screen "
        "and press Add screens.", 403)


class _JobLimits(ctypes.Structure):  # JOBOBJECT_EXTENDED_LIMIT_INFORMATION
    _fields_ = [("process_time", ctypes.c_int64), ("job_time", ctypes.c_int64),
                ("flags", ctypes.c_uint32), ("least_set", ctypes.c_size_t), ("most_set", ctypes.c_size_t),
                ("processes", ctypes.c_uint32), ("affinity", ctypes.c_size_t),
                ("priority", ctypes.c_uint32), ("scheduling", ctypes.c_uint32),
                ("io", ctypes.c_uint64 * 6), ("memory", ctypes.c_size_t * 4)]


@contextlib.contextmanager
def _contained(command: list[str] | str, **options):
    """Popen, without a window, whose program and all that it starts end with this block. On Windows
    a job object holds them, so that nothing left running keeps a file open."""
    if os.name != "nt":
        with subprocess.Popen(command, **options) as process:
            yield process
        return
    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.CreateJobObjectW.restype = ctypes.c_void_p
    kernel32.SetInformationJobObject.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
    kernel32.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    kernel32.TerminateJobObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    ntdll = ctypes.WinDLL("ntdll")
    ntdll.NtResumeProcess.argtypes = [ctypes.c_void_p]
    job = kernel32.CreateJobObjectW(None, None)
    limits = _JobLimits(flags=0x2000)  # end all when the last handle closes, as when this program ends
    kernel32.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits))
    try:
        # Suspended until it is in the job, so that nothing it starts can be outside.
        with subprocess.Popen(command, creationflags=subprocess.CREATE_NO_WINDOW | 0x4, **options) as process:
            try:
                kernel32.AssignProcessToJobObject(job, int(process._handle))
                ntdll.NtResumeProcess(int(process._handle))
                yield process
            finally:
                kernel32.TerminateJobObject(job, 1)
    finally:
        kernel32.CloseHandle(job)


def _run(command: list[str] | str, log: Path, seconds: float, started, slow: str, cannot: str,
         cwd: Path | None = None, env: dict | None = None) -> int:
    """Runs a program without a window, its output in `log`, and ends all it started if it takes
    too long. Answers its exit code."""
    try:
        with open(log, "wb") as out, _contained(
                command, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, cwd=cwd,
                env=env) as process:
            try:
                if started:
                    started(process)
                deadline = time.monotonic() + seconds
                while True:
                    try:
                        return process.wait(max(0, min(0.2, deadline - time.monotonic())))
                    except subprocess.TimeoutExpired:
                        if os.fstat(out.fileno()).st_size > MOST_LOG_BYTES:
                            kill_tree(process)
                            raise _failed(f"Stopped: it wrote more than {MOST_LOG_BYTES >> 20} MB "
                                          "of output", log) from None
                        if time.monotonic() >= deadline:
                            raise
            except BaseException:
                kill_tree(process)
                raise
    except subprocess.TimeoutExpired:
        raise _failed(slow, log) from None
    except OSError as problem:
        raise StoreError(cannot.format(problem), 500) from None


def _failed(why: str, log: Path) -> StoreError:
    with open(log, "rb") as file:
        file.seek(max(0, file.seek(0, os.SEEK_END) - TAIL_BYTES))
        lines = file.read(TAIL_BYTES).decode("utf-8", "replace").splitlines()
    return StoreError("\n".join([why, *lines[-TAIL:]]), 500)


def find_program(name: str, project: Path) -> Path:
    """The program a command starts with. A name with a folder in it is looked for from the project;
    one without only in the folders of PATH, never in the current or the project folder."""
    if name.rstrip(" .") != name:  # Windows drops these, which would hide what kind of file it is
        raise StoreError(f"Not a program name: '{name}'")
    if os.path.dirname(name):
        folders = [project]
    else:
        folders = [Path(each) for each in os.environ.get("PATH", "").split(os.pathsep)
                   if each and Path(each).is_absolute()]
    if os.name != "nt":
        endings = [""]
    elif Path(name).suffix.lower() in PROGRAM_TYPES:
        endings = [""]
    else:
        endings = list(PROGRAM_TYPES)
    for folder in folders:
        for ending in endings:
            path = folder / (name + ending)
            if path.is_file():
                return path
    raise StoreError(f"Cannot find the program '{name}' of {SCREENS_FILE}. It must be a .exe, .com, "
                     ".bat or .cmd, on PATH or given with its folder.")


def command_line(program: Path, arguments: list[str]) -> list[str] | str:
    """What Popen is given. A batch file is run by cmd.exe, which reads its line its own way, so
    characters that mean something to it are refused and every part is quoted."""
    if program.suffix.lower() not in (".bat", ".cmd"):
        return [str(program), *arguments]
    parts = [str(program), *arguments]
    for part in parts:
        if CMD_UNSAFE & set(part):
            found = "".join(sorted(CMD_UNSAFE & set(part))).strip()
            raise StoreError(f"Not run: {program.name} is a batch file, and Windows would take "
                             f"{found or 'a line break'} in this as part of a command: {part}")
    # A backslash before the closing quote would be read by the program as part of it.
    quoted = " ".join(f'"{part}{chr(92) * (len(part) - len(part.rstrip(chr(92))))}"' for part in parts)
    shell = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "cmd.exe"
    # /d: no AutoRun. /v:off: ! stays itself. /s: only the outer quotes are taken off.
    return f'"{shell}" /d /s /v:off /c "{quoted}"'


def check_picture(path: Path) -> None:
    """Raises unless the file is a whole PNG."""
    with open(path, "rb") as file:
        data = file.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise StoreError("The picture is larger than 32 MB")
    image_size(data)
    if image_kind(data) != "png" or b"IEND" not in data[-64:]:
        raise StoreError("Not a whole PNG picture")


def _render_command(names: list[str], folder: Path, project: Path, config: dict, size: str,
                    started) -> list[tuple[str, Path]]:
    """Runs the project's command once for each screen, one after the other."""
    program = find_program(config["command"][0].replace("{project}", str(project)), project)
    width, height = size.split("x")
    log, shots = folder / "render.log", []
    # Or a batch file's bare "node" would be looked for in the project folder first.
    env = dict(os.environ, NoDefaultCurrentDirectoryInExePath="1")
    for number, name in enumerate(names):
        out = folder / f"{number}.png"  # not the screen's name, which Windows might not take
        values = {"name": name, "out": str(out), "width": width, "height": height,
                  "project": str(project)}
        arguments = [PLACEHOLDER.sub(lambda found: values[found[1]], part)
                     for part in config["command"][1:]]
        code = _run(command_line(program, arguments), log, config["seconds"], started,
                    f"The command took more than {config['seconds']} seconds for '{name}'",
                    f"Cannot start {program}: {{}}", project, env)
        if code:
            raise _failed(f"The command for '{name}' ended with {code}", log)
        try:
            check_picture(out)
        except (OSError, StoreError) as problem:
            why = "did not write it" if isinstance(problem, OSError) else str(problem)
            raise _failed(f"No picture of '{name}': the command {why}", log) from None
        shots.append((name, out))
    return shots


def render(names: list[str], folder: Path, project: Path, godot: str, started=None,
           size: str = SHOT_SIZES[0], approved: list[str] | None = None) -> list[tuple[str, Path]]:
    """Draws the screens into a folder outside the project: with the command of its
    companion-screens.json, which must be the `approved` one, else in Godot, which needs a window.

    `started` is given each process, so that the caller can kill it.
    """
    config = project_config(project)
    names = check_screens(names, project)
    size = check_size(size)
    folder = Path(folder).resolve()
    if config:
        if approved != config["command"]:
            raise not_approved(project)
        if folder.is_relative_to(Path(project).resolve()):
            raise StoreError("The folder for temporary files is inside the project, so nothing was run")
        return _render_command(names, folder, Path(project), config, size, started)
    window = [] if size == SHOT_SIZES[0] else ["--window", size]
    command = [godot, "--path", str(project), "-s", "tools/screenshots.gd",
               "--", "--full", "--out", str(folder / "sheet.png"), *window, *names]
    log = folder / "render.log"
    code = _run(command, log, RENDER_SECONDS, started, f"Godot took more than {RENDER_SECONDS} seconds",
                f"Cannot start Godot ({godot}): {{}}\nChoose the Godot program in Settings, or run: "
                f"{COMMAND} settings --godot PATH")
    shots = [(name, folder / f"sheet_{name}.png") for name in names]
    if code or not all(path.is_file() for _, path in shots):
        raise _failed(f"Godot exited with {code} without all the pictures", log)
    return shots


def _layer(number: int, name: str, image: str | None) -> dict:
    return {"id": f"l{number}", "name": name, "visible": True, "locked": image is not None,
            "opacity": 1, "image": image, "objects": []}


def _page(number: int, name: str, size: tuple[int, int], image: str | None) -> dict:
    layers = [_layer(1, "Drawing", None)]
    if image:
        layers = [_layer(1, "Screenshot", image), _layer(2, "Drawing", None)]
    return {"id": f"p{number}", "name": name, "width": size[0], "height": size[1], "layers": layers}


def _check_pages(pages: object) -> None:
    """The outer shape only: the objects belong to the page."""
    def need(good: bool, what: str) -> None:
        if not good:
            raise StoreError(f"Bad {what}")

    def positive(value: object) -> bool:
        return type(value) in (int, float) and value > 0

    need(isinstance(pages, list), "pages")
    for page in pages:
        need(isinstance(page, dict), "page")
        check_id(page.get("id"))
        if page.get("capture") is not None:
            check_id(page["capture"])
        need(isinstance(page.get("name"), str), "page name")
        need(positive(page.get("width")) and positive(page.get("height")), "page size")
        need(isinstance(page.get("layers"), list), "layers")
        if "note" in page:
            check_note(page["note"])
        need(page.get("tick") is None or isinstance(page["tick"], bool), "page 'tick'")
        sent = page.get("sent")
        need(sent is None or (isinstance(sent, dict) and type(sent.get("send")) is int
                              and isinstance(sent.get("print"), str)), "page 'sent'")
        for layer in page["layers"]:
            need(isinstance(layer, dict), "layer")
            check_id(layer.get("id"))
            need(isinstance(layer.get("name"), str), "layer name")
            need(isinstance(layer.get("visible"), bool), "layer 'visible'")
            need(isinstance(layer.get("locked"), bool), "layer 'locked'")
            need(type(layer.get("opacity")) in (int, float), "layer opacity")
            need(isinstance(layer.get("objects"), list), "layer objects")
            if layer.get("image") is not None:
                check_image_name(layer["image"])


def is_link(path: Path) -> bool:
    """A symbolic link or a junction. Cloud placeholders, as in OneDrive, are neither."""
    found = os.lstat(path)
    return stat.S_ISLNK(found.st_mode) or (
        getattr(found, "st_reparse_tag", 0) == getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", -1))


def _contents(path: Path):
    """The path and everything in it, without following links."""
    yield path
    if not is_link(path) and path.is_dir():
        for each in path.iterdir():
            yield from _contents(each)


def _registry(key: str, name: str) -> object:
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as found:
            return winreg.QueryValueEx(found, name)[0]
    except OSError:
        return None


def _no_recycle(paths: list[Path]) -> str | None:
    """Why Windows would delete these for good in place of recycling them, or None."""
    drive = paths[0].anchor
    kernel32 = ctypes.windll.kernel32
    if kernel32.GetDriveTypeW(drive) != 3:  # fixed
        return f"{drive} is not a local disk"
    explorer = r"Software\Microsoft\Windows\CurrentVersion"
    if _registry(explorer + r"\Policies\Explorer", "NoRecycleFiles"):
        return "it is turned off by a policy"
    limit = None
    volume = ctypes.create_unicode_buffer(64)
    if kernel32.GetVolumeNameForVolumeMountPointW(drive, volume, len(volume)):
        guid = volume.value[volume.value.find("{"):volume.value.find("}") + 1]
        key = explorer + rf"\Explorer\BitBucket\Volume\{guid}"
        if _registry(key, "NukeOnDelete"):
            return f"it is turned off for {drive}"
        limit = _registry(key, "MaxCapacity")  # megabytes
    unknown = not isinstance(limit, int)
    if unknown:  # Windows gives a bin more than this unless told otherwise
        limit = shutil.disk_usage(drive).total // 20 // (1024 * 1024)
    size = 0
    for top in paths:
        for path in _contents(top):
            if len(str(path)) >= 260:
                return f"this path is too long for it: {path}"
            if not is_link(path) and path.is_file():
                size += path.stat().st_size
    if size > limit * 1024 * 1024:
        if unknown:
            return f"there is more than {limit} MB, and Windows does not say what it may hold"
        return f"there is more than the {limit} MB it may hold"
    return None


def _free(path: Path, seconds: float = 10) -> None:
    """Fails while something holds the item, or a file in it, open. The window's web view
    takes a moment to let go after it closes."""
    probe = path.with_name(path.name + PROBE)
    if os.path.lexists(probe):
        raise StoreError(f"{probe} is in the way, so nothing was removed")
    try:
        _rename_once_free(path, probe, seconds)
    except PermissionError:
        raise StoreError(f"Something is still using {path}, so nothing was removed") from None
    # Retried by itself: the item must not stay under the other name.
    deadline = time.monotonic() + seconds
    while True:
        try:
            os.rename(probe, path)
            return
        except OSError:
            if os.path.lexists(path) and not os.path.lexists(probe):
                return  # a program starting just now put it back
            if time.monotonic() > deadline:
                raise StoreError(f"Nothing was removed, but an item could not be given its name "
                                 f"back. It is now {probe}; rename it to {path.name}") from None
            time.sleep(0.2)


def _shell_recycle(paths: list[Path]) -> bool:
    """Hands the items to the Windows shell. False if it reports a failure.

    The shell asks before it deletes each item, and says whether it means to recycle it. If not,
    the answer is no, so that nothing is ever deleted for good. SHFileOperation cannot do this.
    """
    def guid(text: str):
        return (ctypes.c_ubyte * 16)(*uuid.UUID(text).bytes_le)

    def call(pointer, index: int, *args) -> int:
        """A method of a COM object, by its place in the object's table."""
        table = ctypes.cast(pointer, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
        kinds = [type(arg) if isinstance(arg, ctypes._SimpleCData) else ctypes.c_void_p for arg in args]
        method = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *kinds)(table[index])
        return method(pointer, *args)

    def check(result: int) -> None:
        if result < 0:
            raise StoreError(f"The Recycle Bin cannot be used (error {result & 0xFFFFFFFF:#x}), "
                             "so nothing was removed")

    def pre_delete(this, flags, item) -> int:
        return 0 if flags & 0x80 else -2147467260  # TSF_DELETE_RECYCLE_IF_POSSIBLE, else E_ABORT

    def query(this, iid, out) -> int:
        out[0] = this
        return 0

    pointer, number = ctypes.c_void_p, ctypes.c_uint32
    # IUnknown, then IFileOperationProgressSink in order: the arguments of each, after `this`.
    methods = [(query, [pointer, ctypes.POINTER(pointer)]), (None, []), (None, [])]
    methods += [(None, kinds) for kinds in (
        [], [ctypes.c_long], [number, pointer, pointer], [number, pointer, pointer, ctypes.c_long, pointer],
        [number, pointer, pointer, pointer], [number, pointer, pointer, pointer, ctypes.c_long, pointer],
        [number, pointer, pointer, pointer], [number, pointer, pointer, pointer, ctypes.c_long, pointer])]
    methods.append((pre_delete, [number, pointer]))
    methods += [(None, kinds) for kinds in (
        [number, pointer, ctypes.c_long, pointer], [number, pointer, pointer],
        [number, pointer, pointer, pointer, number, ctypes.c_long, pointer], [number, number], [], [], [])]
    kept = [ctypes.WINFUNCTYPE(ctypes.c_long, pointer, *kinds)(action or (lambda *given: 0))
            for action, kinds in methods]
    table = (pointer * len(kept))(*(ctypes.cast(method, pointer) for method in kept))
    sink = ctypes.pointer(ctypes.cast(table, pointer))

    ole32, shell32 = ctypes.windll.ole32, ctypes.windll.shell32
    started = ole32.CoInitializeEx(None, 2) >= 0
    operation = pointer()
    try:
        check(ole32.CoCreateInstance(guid("3ad05575-8857-4850-9277-11b85bdb8e09"), None, 0x17,
                                     guid("947aab5f-0a5c-4c13-b4d6-4bf7836fc9f8"),
                                     ctypes.byref(operation)))
        check(call(operation, 5, number(RECYCLE_FLAGS)))  # SetOperationFlags
        cookie = number()
        check(call(operation, 3, sink, ctypes.byref(cookie)))  # Advise
        for path in paths:
            item = pointer()
            check(shell32.SHCreateItemFromParsingName(
                str(path), None, guid("43826d1e-e718-42ee-bc55-a1e261c37bfe"), ctypes.byref(item)))
            try:
                check(call(operation, 18, item, None))  # DeleteItem
            finally:
                call(item, 2)
        result = call(operation, 21)  # PerformOperations
        aborted = ctypes.c_int()
        call(operation, 22, ctypes.byref(aborted))  # GetAnyOperationsAborted
        return result >= 0 and not aborted.value
    finally:
        if operation:
            call(operation, 2)
        if started:
            ole32.CoUninitialize()


def recycle(paths: list[Path]) -> None:
    """Moves files and folders to the Windows Recycle Bin, or raises. Never deletes for good."""
    why = _no_recycle(paths)
    if why:
        raise StoreError(f"The Recycle Bin cannot take it ({why}), so nothing was removed")
    for path in paths:
        _free(path, LOCK_WAIT)
    done = _shell_recycle(paths)
    left = [path for path in paths if os.path.lexists(path)]
    if left or not done:
        raise StoreError("The Recycle Bin did not take everything, and nothing was deleted for "
                         "good. Still there: " + ", ".join(map(str, left or paths)))


class Store:
    def __init__(self, root: Path | None = None) -> None:
        root = data_folder() if root is None else Path(root)
        self.given = Path(os.path.abspath(root))  # not resolved, so a link can still be seen
        self.root = self.given.resolve()
        # Between the server's threads; other processes rely on files being moved into place.
        self.lock = threading.RLock()
        self.restore_probes()

    @property
    def key(self) -> str:
        """Tells this data folder from others, without giving its path away."""
        return hashlib.sha1(str(self.root).lower().encode()).hexdigest()[:12]

    def reach(self) -> None:
        """Makes the data folder if it is not there, or says why it cannot be used."""
        try:
            self.root.mkdir(parents=True, exist_ok=True)
        except OSError as problem:
            raise StoreError(f"{NAME} cannot use its data folder:\n\n{self.root}\n\n"
                             f"Check that the disk or network it is on is there.\n\n({problem})") from None

    def restore_probes(self) -> None:
        """Puts back what a remove-data that was cut off left under its trial name."""
        for probe in list(self.root.glob("*" + PROBE)):
            path = probe.with_name(probe.name.removesuffix(PROBE))
            own = path.name in OWN_FOLDERS or OWN_FILES.fullmatch(path.name)
            if not own or os.path.lexists(path):
                continue
            try:
                _retry(lambda: os.rename(probe, path))
            except OSError as problem:
                if os.path.lexists(probe):
                    raise StoreError(f"Your data is in {probe} and cannot be given its name "
                                     f"back ({problem}). Close what is using it.") from None

    def app_state(self, port: int) -> dict | None:
        """What the running window wrote about itself: {"pid", "control"}."""
        return _read_object(self.root / f"app-{port}.json") or None

    def set_app_state(self, port: int, state: dict | None) -> None:
        path = self.root / f"app-{port}.json"
        if state is None:
            _retry(lambda: path.unlink(missing_ok=True))
        else:
            self.root.mkdir(parents=True, exist_ok=True)
            _write_json(path, state)

    def window_geometry(self) -> dict | None:
        return _read_object(self.root / "window.json") or None

    def set_window_geometry(self, geometry: dict) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        _write_json(self.root / "window.json", geometry)

    def app_ports(self) -> list[int]:
        """The ports a window has written its state for."""
        return _app_ports(self.root)

    def settings(self) -> dict:
        found = _read_object(self.root / "settings.json")
        return {key: found[key] if isinstance(found.get(key), str) else None for key in SETTINGS}

    def set_settings(self, changes: dict) -> dict:
        """Changes the given settings, once every one of them is usable."""
        if not changes.keys() <= set(SETTINGS):
            raise StoreError("The settings are 'project' and 'godot'")
        with self.lock:
            settings = self.settings()
            for key, value in changes.items():
                if value is not None and not isinstance(value, str):
                    raise StoreError(f"'{key}' must be a path or null")
                value = (value or "").strip().strip('"') or None
                if value is not None:
                    if not Path(value).is_absolute():
                        raise StoreError(f"Give the full path, not '{value}'")
                    value = str((check_project if key == "project" else check_godot)(value))
                settings[key] = value
            self.root.mkdir(parents=True, exist_ok=True)
            _write_json(self.root / "settings.json", settings)
        return settings

    def approvals(self) -> dict:
        """The commands the person said may run, by project folder. Only the window adds to them."""
        return _read_object(self.root / "approvals.json")

    def approved(self, project: Path) -> list[str] | None:
        return self.approvals().get(os.path.normcase(str(project)))

    def approval_needed(self, project: Path) -> dict | None:
        """{"project", "command"} to show the person, if the project's command may not run yet."""
        config = project_config(project)
        if not config or self.approved(project) == config["command"]:
            return None
        return {"project": str(project), "command": config["command"]}

    def approve(self, project: str, command: list) -> None:
        """Records the person's yes to this command for this folder. For the window's bridge only:
        no route and no command calls this. Refused if the file says something else by now."""
        folder = check_project(project)
        config = project_config(folder)
        if not config or config["command"] != command:
            raise StoreError(f"{SCREENS_FILE} has changed since it was shown, so nothing was "
                             "approved. Try again.", 409)
        with self.lock:
            found = self.approvals()
            found[os.path.normcase(str(folder))] = config["command"]
            self.root.mkdir(parents=True, exist_ok=True)
            _write_json(self.root / "approvals.json", found)

    def project(self, given: str | None = None) -> Path:
        """The project to draw screens from: the one given, else the setting."""
        value = given or self.settings()["project"]
        if not value:
            raise StoreError(NO_PROJECT, 409)
        return check_project(value)

    def godot(self) -> str:
        """The setting, else the GODOT variable, else `godot` on PATH."""
        return (self.settings()["godot"] or os.environ.get("GODOT")
                or shutil.which("godot") or "godot")

    def remove_data(self) -> tuple[list[str], list[str]]:
        """Recycles what the program made in the data folder, then removes the folder if that left
        it empty. Answers the names moved and the names left."""
        folder = self.given
        if not os.path.lexists(folder):
            return [], []
        if is_link(folder):
            raise StoreError(f"{folder} is a link to another folder, so nothing was removed")
        if not folder.is_dir():
            raise StoreError(f"{folder} is not a folder, so nothing was removed")
        real = folder.resolve()
        # A drive root, or the home or Documents folder, or anything that holds one of them.
        if real.parent == real or any(os.path.samefile(real, above)
                                      for kept in (Path.home(), documents()) if kept.exists()
                                      for above in (kept, *kept.parents)):
            raise StoreError(f"{folder} is not a folder of {NAME}'s own, so nothing was removed")
        own, left = [], []
        for path in sorted(real.iterdir()):
            made = not is_link(path) and (
                (path.name in OWN_FOLDERS and path.is_dir())
                or (OWN_FILES.fullmatch(path.name) is not None and path.is_file()))
            (own if made else left).append(path)
        if own:
            own.sort(key=lambda path: path.name != "sketches")  # if one is refused, the rest stay
            recycle(own)
        if not left:
            folder.rmdir()
        return [path.name for path in own], [path.name for path in left]

    def log(self, text: str) -> None:
        """Adds to app.log, which keeps only its newest part."""
        path = self.root / "app.log"
        with self.lock:
            try:
                self.root.mkdir(parents=True, exist_ok=True)
                with open(path, "ab") as out:
                    out.write(text.encode("utf-8", "replace"))
                if path.stat().st_size > LOG_BYTES:
                    _write(path, path.read_bytes()[-LOG_BYTES // 2:])
            except OSError:
                pass  # logging must never stop the program

    def folder(self, sketch_id: str) -> Path:
        return self.root / "sketches" / check_id(sketch_id)

    def load(self, sketch_id: str) -> dict:
        try:
            return _read_json(self.folder(sketch_id) / "sketch.json")
        except FileNotFoundError:
            raise StoreError("No such sketch", 404) from None

    def create(self, title: str, ask: dict | None = None,
               pictures: list[tuple] | None = None, captures: list[str] | None = None) -> dict:
        """A new sketch with one page per (name, picture) or (name, picture, note).
        None for pictures means no pages. `captures` are what an AI asks the person to capture."""
        if not isinstance(title, str):
            raise StoreError("'title' must be text")
        asked = [check_note(text).strip() for text in captures or []]
        if len(asked) > MOST_CAPTURES or not all(asked):
            raise StoreError(f"Ask for at most {MOST_CAPTURES} captures, each with some text")
        sizes = [image_size(data) for _, data, *_ in pictures or []]
        notes = [check_note(note[0]) if note and note[0] is not None else None
                 for _, _, *note in pictures or []]
        sketch_id = time.strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(2)
        self.folder(sketch_id).mkdir(parents=True)
        pages = [_page(i + 1, name, sizes[i], self._put_image(sketch_id, data))
                 for i, (name, data, *_) in enumerate(pictures or [])]
        for page, note in zip(pages, notes):
            if note is not None:
                page["note"] = note
        if pictures == []:
            pages = [_page(1, "Page 1", BLANK_SIZE, None)]
        stamp = now()
        sketch = {"id": sketch_id, "title": title.strip() or "Untitled", "created": stamp,
                  "updated": stamp, "revision": 1, "notes": "", "ask": ask, "pages": pages}
        if asked:
            sketch["captures"] = [{"id": f"c{i + 1}", "text": text} for i, text in enumerate(asked)]
        _write_json(self.folder(sketch_id) / "sketch.json", sketch)
        return sketch

    def save(self, sketch_id: str, body: dict) -> dict:
        title, notes, pages = body.get("title"), body.get("notes"), body.get("pages")
        if not isinstance(title, str) or not isinstance(notes, str):
            raise StoreError("'title' and 'notes' must be text")
        _check_pages(pages)
        with self.lock:
            sketch = self.load(sketch_id)
            if type(body.get("revision")) is not int or body["revision"] != sketch["revision"]:
                raise StoreError("The sketch has changed since it was opened", 409)
            sketch.update(title=title, notes=notes, pages=pages,
                          revision=sketch["revision"] + 1, updated=now())
            _write_json(self.folder(sketch_id) / "sketch.json", sketch)
        return sketch

    def add_image(self, sketch_id: str, data: bytes) -> str:
        self.load(sketch_id)
        return self._put_image(sketch_id, data)

    def _put_image(self, sketch_id: str, data: bytes) -> str:
        if len(data) > MAX_BYTES:
            raise StoreError("The picture is larger than 32 MB")
        name = f"{hashlib.sha256(data).hexdigest()[:16]}.{image_kind(data)}"
        images = self.folder(sketch_id) / "images"
        with self.lock:
            images.mkdir(exist_ok=True)
            if not (images / name).is_file():
                _write(images / name, data)
        return name

    def image_path(self, sketch_id: str, name: str) -> Path:
        path = self.folder(sketch_id) / "images" / check_image_name(name)
        if not path.is_file():
            raise StoreError("No such picture", 404)
        return path

    def sends(self, sketch_id: str) -> list[tuple[int, Path, dict]]:
        """Finished sends, oldest first: send.json is written last."""
        found = []
        for folder in (self.folder(sketch_id) / "sent").glob("*"):
            if folder.name.isdecimal() and (folder / "send.json").is_file():
                found.append((int(folder.name), folder, _read_json(folder / "send.json")))
        return sorted(found, key=lambda send: send[0])

    @staticmethod
    def is_read(folder: Path) -> bool:
        return (folder / "read").exists()

    @staticmethod
    def brief(folder: Path) -> str:
        """The text of a send's brief.md, naming its pictures where they are now: the data
        folder may have been renamed since it was written."""
        lines = (folder / "brief.md").read_text(encoding="utf-8").split("\n")
        for i, line in enumerate(lines):
            kind, found, path = line.partition(": ")
            if found and kind in ("Drawn", "Original"):
                lines[i] = f"{kind}: {folder / Path(path).name}"
        return "\n".join(lines)

    @staticmethod
    def mark_read(folder: Path) -> None:
        (folder / "read").touch()

    def ids(self) -> list[str]:
        return [path.parent.name for path in (self.root / "sketches").glob("*/sketch.json")
                if ID.fullmatch(path.parent.name)]

    def summaries(self) -> list[dict]:
        """Newest first. `unread` is about the latest send."""
        found = []
        for sketch_id in self.ids():
            try:
                sketch = self.load(sketch_id)
                sends = self.sends(sketch_id)
                found.append({"id": sketch_id, "title": sketch["title"], "updated": sketch["updated"],
                              "pages": len(sketch["pages"]), "sends": len(sends),
                              "asking": bool(sketch["ask"]) and not sketch["ask"]["answered"],
                              "unread": bool(sends) and not self.is_read(sends[-1][1])})
            except (OSError, ValueError, KeyError, TypeError):
                continue  # one damaged sketch must not hide the others
        return sorted(found, key=lambda item: item["updated"], reverse=True)

    def _listener(self, listener_id: str) -> Path:
        return self.root / "listeners" / f"{check_id(listener_id)}.json"

    def touch_listener(self, listener_id: str, label: str, sketch_id: str | None) -> None:
        path = self._listener(listener_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        _write_json(path, {"id": listener_id, "label": label, "sketch": sketch_id,
                           "pid": os.getpid()})

    def keep_listener(self, listener_id: str) -> bool:
        """Shows the listener is alive. False once its file is gone, which tells it to stop.
        Never makes the file again, so a removal cannot be undone by accident."""
        try:
            _retry(lambda: os.utime(self._listener(listener_id)))
        except FileNotFoundError:
            return False
        return True

    def remove_listeners(self) -> None:
        for path in (self.root / "listeners").glob("*.json"):
            _retry(lambda: path.unlink(missing_ok=True))

    def remove_listener(self, listener_id: str) -> None:
        _retry(lambda: self._listener(listener_id).unlink(missing_ok=True))

    def listeners(self) -> list[dict]:
        """Live ones only."""
        found = []
        for path in sorted((self.root / "listeners").glob("*.json")):
            try:
                if time.time() - path.stat().st_mtime <= STALE_SECONDS:
                    found.append(_read_json(path))
            except (OSError, ValueError):
                continue
        return found

    def send(self, sketch_id: str, body: dict) -> dict:
        target, listener = body.get("target"), body.get("listener")
        choice, notes, pages = body.get("choice"), body.get("notes"), body.get("pages")
        if target not in ("new", "this"):
            raise StoreError("'target' must be 'new' or 'this'")
        if listener is not None:
            check_id(listener)
        if choice is not None and not isinstance(choice, str):
            raise StoreError("'choice' must be text or null")
        if not isinstance(notes, str):
            raise StoreError("'notes' must be text")
        if not isinstance(pages, list):
            raise StoreError("'pages' must be a list")
        with self.lock:
            sketch = self.load(sketch_id)
            live = {item["id"]: item for item in self.listeners()}
            if listener in live and live[listener]["sketch"] not in (None, sketch_id):
                raise StoreError("That session is waiting for another sketch")

            if not pages and not sketch["ask"]:
                raise StoreError("There is nothing to send")

            # Which capture request each saved page answers.
            asked = {item["id"]: item["text"] for item in sketch.get("captures") or []}
            answers = {page["id"]: asked.get(page.get("capture")) for page in sketch["pages"]}

            # Every picture is found before anything is made.
            copies, listed, used = [], [], set()
            for page in pages:
                if not isinstance(page, dict) or not isinstance(page.get("name"), str):
                    raise StoreError("Each page needs a name")
                layers = page.get("layers")
                if not isinstance(layers, list) or not all(isinstance(x, str) for x in layers):
                    raise StoreError("Page 'layers' must be a list of names")
                base = re.sub(r"[^A-Za-z0-9_-]+", "-", page["name"]).strip("-")[:40] or "page"
                stem, number = base, 2
                while stem.lower() in used:
                    stem, number = f"{base}-{number}", number + 1
                used.add(stem.lower())
                note = check_note(page.get("note", ""))
                marked = page.get("marked", True)
                if not isinstance(marked, bool):
                    raise StoreError("Page 'marked' must be true or false")
                pins = check_pins(page.get("pins", []))
                # Nobody needs to look at an untouched copy of the original.
                kinds = ["drawn"] if marked or page.get("original") is None else []
                if page.get("original") is not None:
                    kinds.append("original")
                files = {}
                for kind in kinds:
                    source = self.image_path(sketch_id, page.get(kind))
                    files[kind] = f"{stem}-{kind}{source.suffix}"
                    copies.append((source, files[kind]))
                listed.append({"id": page.get("id"), "name": page["name"], "note": note,
                               "marked": marked, "layers": layers, **files})
                if isinstance(page.get("id"), str) and answers.get(page["id"]):
                    listed[-1]["capture"] = answers[page["id"]]
                if pins:  # their places mean nothing without the size of the picture
                    width, height = image_size(source.read_bytes())
                    listed[-1].update(pins=pins, size=f"{width}x{height}")

            sent = self.folder(sketch_id) / "sent"
            sent.mkdir(exist_ok=True)
            number = max((int(p.name) for p in sent.iterdir() if p.name.isdecimal()), default=0) + 1
            folder = sent / str(number)
            folder.mkdir()
            for source, name in copies:
                _write(folder / name, source.read_bytes())
            brief = folder / "brief.md"
            _write(brief, _brief(sketch, target, choice, notes, listed, folder).encode("utf-8", "replace"))
            answered_now = bool(sketch["ask"]) and not sketch["ask"]["answered"]
            if answered_now:
                sketch["ask"]["answered"] = True
                sketch.update(revision=sketch["revision"] + 1, updated=now())
                _write_json(self.folder(sketch_id) / "sketch.json", sketch)
            _write_json(folder / "send.json", {
                "send": number, "target": target, "listener": listener, "choice": choice,
                "notes": notes, "pages": listed, "sent": now()})
        # A listener that was just killed still looks live, so only the read marker counts.
        # Waited for outside the lock.
        deadline = time.monotonic() + (READ_SECONDS if listener in live else 0)
        while not self.is_read(folder) and time.monotonic() < deadline:
            time.sleep(0.1)
        return {"send": number, "delivered": self.is_read(folder), "revision": sketch["revision"],
                "answered_now": answered_now,
                "paste": f"I drew on a sketch for you. Read this file and the pictures beside it, "
                         f"then do what it asks: {brief}"}


def _one_line(value: str) -> str:
    return " ".join(value.split())


def _quoted(value: str) -> list[str]:
    """What the user wrote, so that no line of it can look like part of the brief."""
    return [f"> {line}" for line in value.splitlines()]


def _pin_line(pin: dict) -> str:
    at = f"({pin['x']}, {pin['y']})"
    if "x2" not in pin:
        return f"- {pin['number']}: at {at}"
    return f"- {pin['number']}: points to ({pin['x2']}, {pin['y2']}), number at {at}"


def _labels(strip: list[dict], pages: list[dict]) -> tuple[list[str], list[str]]:
    """Names for the sent pages and for the ones left out. A name that two screenshots share
    is followed by their place in the strip."""
    names = [_one_line(str(page.get("name", ""))) for page in strip]
    left = dict(enumerate(strip))

    def label(name: str, place: int | None) -> str:
        if place is None or names.count(name) < 2:
            return name
        return f"{name} (number {place + 1} in the strip)"

    sent = []
    for page in pages:
        name = _one_line(page["name"])
        place = next((i for i, each in left.items() if page["id"] and each.get("id") == page["id"]), None)
        if place is None:
            place = next((i for i in left if names[i] == name), None)
        left.pop(place, None)
        sent.append(label(name, place))
    return sent, [label(names[i], i) for i in left]


def _brief(sketch: dict, target: str, choice: str | None, notes: str,
           pages: list[dict], folder: Path) -> str:
    where = "start a new session" if target == "new" else "carry on in this session"
    lines = [f"# {_one_line(sketch['title'])}", "", f"Target: {target} ({where})"]
    if sketch["ask"]:
        lines += ["", "## Question", *_quoted(_one_line(str(sketch["ask"]["question"])))]
    if choice is not None:
        lines += ["", f"Choice: {_one_line(choice)}"]
    labels, left = _labels(sketch["pages"], pages)
    for number, (page, label) in enumerate(zip(pages, labels), 1):
        lines += ["", f"## {number} of {len(pages)}: {label}"]
        if page.get("capture"):
            lines += ["Answers your capture request:", *_quoted(page["capture"])]
        lines += ["Note:", *_quoted(page["note"])] if page["note"].strip() else ["No note"]
        if page.get("pins"):
            lines += [f"Picture size: {page['size']}", "Pins:", *map(_pin_line, page["pins"])]
        if not page["marked"]:
            lines.append("No drawing on this page")
        if "drawn" in page:
            lines.append(f"Drawn: {folder / page['drawn']}")
        if "original" in page:
            lines.append(f"Original: {folder / page['original']}")
        lines.append(f"Layers: {', '.join(map(_one_line, page['layers'])) or '(none)'}")
    if left:
        lines += ["", f"Not sent: {', '.join(left)}"]
    lines += ["", "## Overall note", *(_quoted(notes) if notes.strip() else ["(none)"])]
    return "\n".join(lines) + "\n"
