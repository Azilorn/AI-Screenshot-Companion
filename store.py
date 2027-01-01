"""Sketches on disk, and what server.py and companion.py share. docs/design.md is the contract.

This is the only code that reads or writes the data folder and sketch files. A sketch is one
.sketch file, a zip; it may have been made by someone else, so everything in it is checked.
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
import sys
import threading
import time
import unicodedata
import uuid
import zipfile
import zlib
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
try:
    VERSION = (SOURCE / "VERSION").read_text(encoding="utf-8").strip()
except OSError:
    VERSION = "unknown"
# In the data folder. SKETCHES holds nothing but .sketch files. "sketches" is where versions
# before 2.0.0 kept a folder for each sketch: on Windows the two names are one folder.
SKETCHES, SENT, UNSAVED, OLD_FORMAT = "Sketches", "Sent", "Unsaved", "Old format"
OLD_SKETCHES = "sketches"
# What the program itself makes in the data folder, and so all that remove-data takes away.
# SESSIONS holds the Claude sessions that joined; LINE, the sends waiting for them.
SESSIONS, LINE = "claude", "line"
# And STARTS, the new Claude sessions that the window asked for by a link.
STARTS = "start"
OWN_FOLDERS = (SKETCHES, OLD_SKETCHES, SENT, UNSAVED, OLD_FORMAT, SESSIONS, LINE, STARTS, "listeners", "webview")
_OWN = (r"(app-\d{1,5}\.json|window\.json|app\.log|settings\.json|approvals\.json|known\.json"
        r"|converted\.json|convert\.lock"
        r"|known\.lock|converting\.json|line\.lock|closed\.json|projects\.json|options\.json)")
OWN_FILES = re.compile(rf"{_OWN}|\.{_OWN}\.[0-9a-f]{{8}}\.tmp")
DEFAULT_PORT = 8797 if TEST else 8766
# `keep` running by the clock when the window is closed; `told` that it does.
OPTIONS = {"shortcut_on": True, "shortcut": "Ctrl+Shift+PrintScreen", "keep": True, "told": False}
# Seconds Setup and the uninstaller wait for a data folder in use. The web view was measured to hold
# it for over 9 seconds after its window closed.
LOCK_WAIT = 60
PROBE = ".sketch-probe"  # what an item is called while remove-data tries whether it is free
# Recycle, without any question or window; FOFX_RECYCLEONDELETE and FOFX_EARLYFAILURE.
RECYCLE_FLAGS = 0x40 | 0x10 | 0x4 | 0x400 | 0x80000 | 0x100000
MAX_BYTES = 32 * 1024 * 1024  # a picture, or a request
MAX_PINS = 200  # on one sent page
MAX_PIN_VALUE = 100000
MAX_PIN_TEXT = 500
MOST_CLOSEUPS = 12  # on one sent page
# Sends to a Claude session. One that was taken and is nowhere in the transcript by then goes back in
# the line. After SOON_TRIES it is only tried again every LATER_SECONDS, and after MOST_TRIES not at all.
RECEIVE_SECONDS = 30.0
SOON_TRIES, LATER_SECONDS, MOST_TRIES = 3, 600.0, 10
ARMED_SECONDS = 3.0  # a new waiter gives the transcript this long before it takes one again
OLD_SECONDS = 24 * 3600  # a send that waited this long waits for the person
COMPLETE_SECONDS = 10.0  # a send in the line with no send.json by then was cut off while saved
CLOSED_SECONDS = 600.0  # how long after shutdown no hook starts to wait
TOUCH_SECONDS = 2.0  # how often a Claude session's waiter shows it is alive
SESSION_STALE_SECONDS = 7.0  # and after how long without that it counts as gone
CLEAR_SECONDS = 60.0  # between a session's /clear and the start of the one after it
MOVED_SECONDS = 30 * 24 * 3600  # how long the choice of a cleared session is still followed
START_SECONDS = 7 * 24 * 3600  # how long a new session's start is kept for its first prompt
PROMPT_LOCK_SECONDS = 1.0  # the prompt hook holds up the person's prompt, so it waits no longer
MOST_NAME = 100  # characters of a session's name
ASK_SECONDS = 15  # a session that starts by itself and has not: Claude may be asking something
MOST_PROJECTS = 10  # folders used for a new session that are remembered
MOST_ROW = 64 * 1024 * 1024  # of a transcript
# In the row Claude writes when it keeps a wake for the person's next prompt.
WAKE_LIMIT = b"started no turn: hook wake limit reached"
JOINERS = "\u200c\u200d"  # invisible, but emoji and some scripts need them
STALE_SECONDS = 5.0
READ_SECONDS = 3.0  # how long a send waits for its listener to read it
BLANK_SIZE = (1280, 720)
LOG_BYTES = 100 * 1024
NOTE_CHARS = 20000  # the most a screenshot's note may hold
MOST_CAPTURES = 4  # that an AI may ask for in one sketch
ID = re.compile(r"[a-z0-9-]{1,40}")
# A picture in a send's folder: "<page>-drawn.png", and no path.
SENT_PICTURE = re.compile(r"[A-Za-z0-9_-]{1,80}\.(png|jpg|webp)")
REMOVED = "Pictures removed by the person after they were sent"
CLOSEUP_LINE = "  Close-up"  # under its number in brief.md
PICTURE_LINES = ("Drawn", "Original", CLOSEUP_LINE)  # the lines that name a picture by its path
IMAGE = re.compile(r"[0-9a-f]{16}\.(png|jpg|webp)")
IMAGE_TYPES = {"png": "image/png", "jpg": "image/jpeg", "webp": "image/webp"}
# A .sketch file: these two kinds of names and no others, within these limits.
SUFFIX = ".sketch"
DOCUMENT = "sketch.json"
ENTRY = re.compile(r"sketch\.json|images/[0-9a-f]{16}\.(png|jpg|webp)")
MOST_ENTRIES = 2000
MOST_DIRECTORY_BYTES = 512 * 1024  # of the zip's list of entries, which is read whole
MOST_FILE_BYTES = 1024 * 1024 * 1024
MOST_UNPACKED_BYTES = 1024 * 1024 * 1024
# A save request is at most MAX_BYTES, and a sketch.json holds little more than one. The same limit
# for writing and reading.
MOST_DOCUMENT_BYTES = MAX_BYTES + 256 * 1024
TOO_LARGE = ("This sketch is too large to save: its drawing data is over 32 MB. Remove some strokes, "
             "or split it between two sketches.")
# What the page writes in an object: colors, and how far a number may go.
COLOR = re.compile(r"#[0-9a-fA-F]{6}")
DEFAULT_COLOR = "#e5383b"
MOST_COORDINATE = 1_000_000
MOST_OBJECT_SIZE = 10_000
MOST_TEXT = 100_000
MOST_SIDE = 65535
MOST_PIXELS = 200_000_000
# File names.
UNTITLED = "Untitled sketch"
NAME_CHARS = 100
MOST_PATH = 250  # Windows' 260, with a margin
REFUSED = '<>:"/\\|?*'
BIDI = "\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"  # turn a name around
RESERVED = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$",
            *(f"{each}{n}" for each in ("COM", "LPT") for n in "0123456789\u00b9\u00b2\u00b3")}
UNSAVED_SECONDS = 7 * 24 * 3600  # how long a picture that is in no file is kept


class StoreError(Exception):
    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


class BadSketch(StoreError):
    """A .sketch file that is damaged or is not one. It is never changed."""

    def __init__(self, path: Path, why: str) -> None:
        super().__init__(f"This sketch file is damaged or is not a sketch, so it was not opened or "
                         f"changed:\n{path}\n({why})", 422)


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


PIN_SHAPES = {"box": "box", "ellipse": "circle"}  # as kept, and as the brief says it


def check_pins(value: object) -> list[dict]:
    """The numbered pins of a sent page: where each number is, and where its arrow points."""
    if not isinstance(value, list) or len(value) > MAX_PINS:
        raise StoreError(f"Page 'pins' must be a list of at most {MAX_PINS}")
    for pin in value:
        keys = {"number", "x", "y"}
        ends = set()
        if isinstance(pin, dict) and ("shape" in pin or "around" in pin):
            ends = {"shape", "around"}  # a box or circle, by the corners around it
            around = pin.get("around")
            if not (pin.get("shape") in PIN_SHAPES and isinstance(around, list) and len(around) == 4
                    and all(type(each) is int and abs(each) <= MAX_PIN_VALUE for each in around)):
                raise StoreError("A pin's 'shape' is 'box' or 'ellipse', with four whole numbers 'around' it")
        elif isinstance(pin, dict) and ("x2" in pin or "y2" in pin):
            keys |= {"x2", "y2"}
        if not (isinstance(pin, dict) and set(pin) - {"text"} - ends == keys
                and all(type(pin[k]) is int and abs(pin[k]) <= MAX_PIN_VALUE for k in keys)):
            raise StoreError("A pin needs whole numbers 'number', 'x' and 'y', and may add 'x2', 'y2' "
                             "and 'text'")
        text = pin.get("text", "")
        if not isinstance(text, str) or len(text) > MAX_PIN_TEXT:
            raise StoreError(f"A pin's 'text' must be text of at most {MAX_PIN_TEXT} characters")
    return value


def check_closeups(value: object, without: object) -> tuple[list[dict], list[int]]:
    """The close-ups of a sent page, each a picture for some numbers and the part of the page it
    shows, and the numbers that got none."""
    def whole(found: object, most: int) -> bool:
        return (isinstance(found, list) and len(found) <= most
                and all(type(each) is int and abs(each) <= MAX_PIN_VALUE for each in found))

    if not (isinstance(value, list) and len(value) <= MOST_CLOSEUPS
            and all(isinstance(each, dict) and whole(each.get("numbers"), MAX_PINS) and each["numbers"]
                    and whole(each.get("around"), 4) and len(each["around"]) == 4 for each in value)):
        raise StoreError(f"Page 'closeups' must be a list of at most {MOST_CLOSEUPS}, each with an 'image', "
                         "its 'numbers' and the four whole numbers 'around' it")
    if not whole(without, MAX_PINS):
        raise StoreError("Page 'no_closeup' must be a list of numbers")
    return value, without


def pin_text(value: str) -> str:
    """A number's text as it is kept: one line. Spaces stay as they were typed."""
    return "".join(" " if unicodedata.category(c) in ("Cc", "Zl", "Zp") else c
                   for c in value)[:MAX_PIN_TEXT]


def plain(text: str) -> str:
    """Without characters that are invisible or turn text around, which could hide something from
    the person that the AI still reads. The tag block, which can spell out text, is all such."""
    return "".join(c for c in text if c in JOINERS
                   or not ("\U000e0000" <= c <= "\U000e007f" or unicodedata.category(c) == "Cf"))


def session_name(value: object) -> str:
    """A new session's name as it is used: one line, without control or invisible characters."""
    if not isinstance(value, str) or len(value) > 10 * MOST_NAME:
        raise StoreError(f"A session's name is text of at most {MOST_NAME} characters")
    text = "".join(c for c in plain(pin_text(value)) if unicodedata.category(c) != "Cs")
    return " ".join(text.split())[:MOST_NAME].strip()


def _fresh(since: float, seconds: float) -> bool:
    """Whether `since` is less than `seconds` ago. A time in the future is not, as the clock was
    changed; half a second of it is only the clock's own grain."""
    return -0.5 <= time.time() - since < seconds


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


def _layer(number: int, name: str, image: str | None) -> dict:
    return {"id": f"l{number}", "name": name, "visible": True, "locked": image is not None,
            "opacity": 1, "image": image, "objects": []}


def _page(number: int, name: str, size: tuple[int, int], image: str | None) -> dict:
    layers = [_layer(1, "Drawing", None)]
    if image:
        layers = [_layer(1, "Screenshot", image), _layer(2, "Drawing", None)]
    return {"id": f"p{number}", "name": name, "width": size[0], "height": size[1], "layers": layers}


def _check_pages(pages: object) -> None:
    """The outer shape, and every picture named: the rest of an object belongs to the page."""
    def need(good: bool, what: str) -> None:
        if not good:
            raise StoreError(f"Bad {what}")

    def side(value: object) -> bool:
        return type(value) in (int, float) and 0 < value <= MOST_SIDE

    need(isinstance(pages, list), "pages")
    for page in pages:
        need(isinstance(page, dict), "page")
        check_id(page.get("id"))
        if page.get("capture") is not None:
            check_id(page["capture"])
        need(isinstance(page.get("name"), str), "page name")
        need(side(page.get("width")) and side(page.get("height")), "page size")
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
            for each in layer["objects"]:
                need(isinstance(each, dict), "object")
                if each.get("type") == "image":
                    check_image_name(each.get("image"))


def _check_sketch(sketch: object) -> None:
    """A whole sketch.json, such as one from a file a stranger made."""
    def need(good: bool, what: str) -> None:
        if not good:
            raise StoreError(f"Bad {what}")

    need(isinstance(sketch, dict), "sketch")
    check_id(sketch.get("id"))
    for key in ("title", "created", "updated", "notes"):
        need(isinstance(sketch.get(key), str), f"'{key}'")
    need(type(sketch.get("revision")) is int and sketch["revision"] >= 0, "'revision'")
    ask = sketch.get("ask")
    need(ask is None or (isinstance(ask, dict) and isinstance(ask.get("question"), str)
                         and isinstance(ask.get("choices"), list)
                         and all(isinstance(each, str) for each in ask["choices"])
                         and isinstance(ask.get("answered"), bool)), "'ask'")
    captures = sketch.get("captures", [])
    need(isinstance(captures, list), "'captures'")
    for each in captures:
        need(isinstance(each, dict) and isinstance(each.get("text"), str), "capture request")
        check_id(each.get("id"))
    _check_pages(sketch.get("pages"))


def _number(value: object, low: float, high: float) -> bool:
    return type(value) in (int, float) and low <= value <= high  # False for NaN and Infinity too


def _repair_object(found: dict) -> dict | None:
    """The object with only what the page writes for its type, or None if it cannot be drawn."""
    kind = found.get("type")
    good: dict = {"type": kind}
    if isinstance(found.get("id"), str) and 0 < len(found["id"]) <= 80:
        good["id"] = found["id"]

    def take(key: str, low: float = -MOST_COORDINATE, high: float = MOST_COORDINATE) -> bool:
        value = found.get(key)
        if type(value) not in (int, float) or value != value:
            return False
        good[key] = min(max(value, low), high)
        return True

    def points(least: int) -> bool:
        listed = found.get("points")
        kept = []
        for point in listed if isinstance(listed, list) else []:
            if (isinstance(point, list) and len(point) in (2, 3)
                    and all(_number(each, -MOST_COORDINATE, MOST_COORDINATE) for each in point[:2])):
                pressure = point[2] if len(point) == 3 and _number(point[2], 0, 1) else 0.5
                kept.append([point[0], point[1], pressure])
        good["points"] = kept
        return len(kept) >= least

    def color() -> None:
        value = found.get("color")
        good["color"] = value if isinstance(value, str) and COLOR.fullmatch(value) else DEFAULT_COLOR

    def size(low: float) -> bool:
        return take("size", low, MOST_OBJECT_SIZE)

    if kind == "erase":
        rect = found.get("rect")
        if rect is not None:
            if not (isinstance(rect, list) and len(rect) == 4
                    and all(_number(each, -MOST_COORDINATE, MOST_COORDINATE) for each in rect)):
                return None
            good["rect"] = rect
        return good if size(0) and points(0 if rect else 1) else None
    if kind == "image":
        good["image"] = found.get("image")  # its name is checked with the outer shape
        whole = take("x") and take("y") and take("width", 1, MOST_COORDINATE) and take("height", 1, MOST_COORDINATE)
        return good if whole else None
    color()
    if kind in ("pen", "highlight"):
        return good if size(0.5) and points(1) else None
    if kind in ("line", "arrow", "box", "ellipse"):
        if not (size(0.5) and all([take(key) for key in ("x1", "y1", "x2", "y2")])):
            return None
        if kind in ("box", "ellipse"):
            if isinstance(found.get("fill"), str) and COLOR.fullmatch(found["fill"]):
                good["fill"] = found["fill"]
                if found.get("outline") is False:
                    good["outline"] = False
        return good
    if kind == "text":
        text = found.get("text")
        if not (isinstance(text, str) and size(1) and take("x") and take("y")):
            return None
        good["text"] = text[:MOST_TEXT]
        return good
    if kind == "pin":
        if not (size(4) and take("x") and take("y") and take("number", 0, MOST_COORDINATE)):
            return None
        good["number"] = int(good["number"])
        if isinstance(found.get("text"), str) and found["text"]:
            good["text"] = pin_text(found["text"])
        if "x2" in found or "y2" in found:
            if not (take("x2") and take("y2")):
                good.pop("x2", None)
        if found.get("shape") in ("box", "ellipse") and "x2" in good and "y2" in good:
            if take("w", 1, MOST_COORDINATE) and take("h", 1, MOST_COORDINATE):
                good["shape"] = found["shape"]
            else:
                good.pop("w", None)
        return good
    return None


def repair_objects(pages: list[dict]) -> int:
    """Repairs or drops, in place, what is wrong in the objects and layers of a sketch from a file.
    Answers how many were. Fields the page never writes are left out without counting."""
    wrong = 0
    for page in pages:
        for layer in page["layers"]:
            if not 0 <= layer["opacity"] <= 1:
                layer["opacity"] = min(max(layer["opacity"], 0), 1)
                wrong += 1
            kept = []
            for found in layer["objects"]:
                good = _repair_object(found)
                if good is None:
                    wrong += 1
                    continue
                if "id" not in good:
                    good["id"] = f"o{secrets.token_hex(4)}"
                wrong += any(key not in good or good[key] != found[key] for key in found if key in
                             ("color", "size", "fill", "points", "x", "y", "x1", "y1", "x2", "y2", "shape", "w", "h",
                              "width", "height", "text", "number", "rect"))
                kept.append(good)
            layer["objects"] = kept
    return wrong


def _request(sketch: dict) -> str | None:
    """Tells one question and set of capture requests from another; None if there is neither."""
    ask, captures = sketch.get("ask"), sketch.get("captures") or []
    if not ask and not captures:
        return None
    return _stamp(json.dumps([ask and [ask["question"], ask["choices"]],
                              [each["text"] for each in captures]]).encode("ascii"))


def _references(pages: list[dict]) -> list[str]:
    """The pictures the pages use, without repeats."""
    found = []
    for page in pages:
        for layer in page["layers"]:
            found.append(layer.get("image"))
            found += [each["image"] for each in layer["objects"] if each.get("type") == "image"]
    return list(dict.fromkeys(name for name in found if name is not None))


def picture_name(data: bytes) -> str:
    return f"{hashlib.sha256(data).hexdigest()[:16]}.{image_kind(data)}"


def _stamp(document: bytes) -> str:
    """Tells one saved state of a sketch from any other, however it came about."""
    return hashlib.sha256(document).hexdigest()[:16]


@contextlib.contextmanager
def _archive(path: Path):
    """The zip of a .sketch file, once its names and sizes are within the limits. BadSketch for
    anything wrong with it, here or while it is read; OSError if it cannot be got at."""
    def need(good: bool, why: str) -> None:
        if not good:
            raise BadSketch(path, why)

    try:
        with open(path, "rb") as file:
            size = file.seek(0, os.SEEK_END)
            need(size <= MOST_FILE_BYTES, "it is too large")
            # Looked at before zipfile reads the list of entries into memory.
            file.seek(max(0, size - 65557))
            tail = file.read()
            at = tail.rfind(b"PK\x05\x06")
            need(at >= 0 and len(tail) - at >= 22, "it is not a whole zip")
            entries, directory = struct.unpack("<HI", tail[at + 10:at + 16])
            need(entries <= MOST_ENTRIES and directory <= MOST_DIRECTORY_BYTES
                 and not (at >= 20 and tail[at - 20:at - 16] == b"PK\x06\x07"), "it holds too much")
            file.seek(0)
            with zipfile.ZipFile(file) as archive:
                found = archive.infolist()
                need(len(found) <= MOST_ENTRIES, "it holds too much")
                names, total = set(), 0
                for entry in found:
                    name = entry.orig_filename
                    need(bool(ENTRY.fullmatch(name)) and name not in names,
                         "it holds something a sketch does not")
                    need(not entry.flag_bits & 1
                         and entry.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED),
                         "it is packed in an unknown way")
                    most = MOST_DOCUMENT_BYTES if name == DOCUMENT else MAX_BYTES
                    need(entry.file_size <= most, "something in it is too large")
                    names.add(name)
                    total += entry.file_size
                need(total <= MOST_UNPACKED_BYTES, "it holds too much")
                need(DOCUMENT in names, f"it has no {DOCUMENT}")
                yield archive
    except (zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError, KeyError, ValueError,
            RecursionError, OverflowError, struct.error) as problem:
        raise BadSketch(path, str(problem) or type(problem).__name__) from None


def _entry(archive: zipfile.ZipFile, name: str) -> bytes:
    most = MOST_DOCUMENT_BYTES if name == DOCUMENT else MAX_BYTES
    with archive.open(name) as entry:
        data = entry.read(most + 1)  # not by what the zip says its size is
    if len(data) > most:
        raise ValueError("something in it is too large")
    return data


def _document(path: Path, archive: zipfile.ZipFile) -> tuple[dict, str]:
    def refuse(constant: str):
        raise ValueError(constant)

    def finite(text: str) -> float:
        value = float(text)
        return value if abs(value) != float("inf") else refuse(text)

    data = _entry(archive, DOCUMENT)
    sketch = json.loads(data.decode("utf-8"), parse_constant=refuse, parse_float=finite)
    try:
        _check_sketch(sketch)
    except StoreError as problem:
        raise BadSketch(path, str(problem)) from None
    return sketch, _stamp(data)


def _check_picture(name: str, data: bytes) -> None:
    """By its first bytes, its size and, as its name is taken from them, all its bytes."""
    if picture_name(data) != name:
        raise StoreError(f"The picture {name} is not what its name says")
    width, height = image_size(data)
    if width > MOST_SIDE or height > MOST_SIDE or width * height > MOST_PIXELS:
        raise StoreError(f"The picture {name} is too large")


def read_file(path: Path) -> tuple[dict, str, dict[str, bytes]]:
    """A whole .sketch file, checked: sketch.json, its stamp and the pictures it uses."""
    with _archive(path) as archive:
        sketch, stamp = _document(path, archive)
        pictures = {}
        for name in _references(sketch["pages"]):
            pictures[name] = _entry(archive, f"images/{name}")
            try:
                _check_picture(name, pictures[name])
            except StoreError as problem:
                raise BadSketch(path, str(problem)) from None
    return sketch, stamp, pictures


def write_file(path: Path, sketch: dict, pictures: dict[str, bytes], new: bool = False,
               moved_from: Path | None = None) -> str:
    """Writes a .sketch file beside where it goes, reads it back, then puts it there in one step.
    `new` never takes the place of a file. `moved_from` is the name the sketch has until now. A
    failure leaves what was there as it was. Answers the stamp."""
    # Compact and not escaped, so that it is no larger than the request it came in. A stray half of a
    # character from a browser is written as the escape that JSON has for it.
    document = json.dumps(sketch, ensure_ascii=False, separators=(",", ":")).encode("utf-8", "backslashreplace")
    if (len(document) > MOST_DOCUMENT_BYTES or len(pictures) + 1 > MOST_ENTRIES
            or len(document) + sum(map(len, pictures.values())) > MOST_UNPACKED_BYTES):
        raise StoreError(TOO_LARGE, 413)
    temporary = path.with_name(f".sketch-{secrets.token_hex(4)}.tmp")
    try:
        with open(temporary, "xb") as file:
            with zipfile.ZipFile(file, "w") as archive:
                archive.writestr(DOCUMENT, document, compress_type=zipfile.ZIP_DEFLATED)
                for name, data in pictures.items():
                    archive.writestr(f"images/{name}", data, compress_type=zipfile.ZIP_STORED)
            file.flush()
            os.fsync(file.fileno())
        try:
            _, stamp, written = read_file(temporary)
        except BadSketch as problem:
            raise StoreError(f"Not saved, as what was written does not read back. {problem}", 500) from None
        if stamp != _stamp(document) or written != pictures:
            raise StoreError("Not saved, as what was written does not read back", 500)
        renamed = moved_from is not None and moved_from.name != path.name
        if renamed:
            _retry(lambda: os.rename(moved_from, path))
        try:
            if new:
                if os.name != "nt" and os.path.lexists(path):
                    raise FileExistsError(path)
                _retry(lambda: os.rename(temporary, path))
            else:
                _retry(lambda: os.replace(temporary, path))
        except OSError:
            if renamed:
                _retry(lambda: os.rename(path, moved_from))
            raise
    finally:
        temporary.unlink(missing_ok=True)
    return stamp


def _units(text: str) -> int:
    """How long Windows counts it to be: in UTF-16 units."""
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


def file_stem(title: str, folder: Path) -> str:
    """The name, without .sketch, that a file in the folder gets for this title."""
    text = "".join("-" if c in REFUSED or c in BIDI or unicodedata.category(c) in ("Cc", "Cs") else c
                   for c in " ".join(title.split())).rstrip(". ")
    room = max(8, MOST_PATH - _units(str(folder)) - len("\\ (999)" + SUFFIX))
    text = text[:NAME_CHARS]
    while _units(text) > room:
        text = text[:-1]
    text = text.strip().rstrip(". ")
    if text.split(".")[0].rstrip().upper() in RESERVED:
        text = "_" + text
    return text or UNTITLED


def free_path(folder: Path, title: str, own: Path | None = None) -> Path:
    """Where a sketch with this title goes: "(2)" and so on if another file has the name."""
    stem, number = file_stem(title, folder), 1
    while True:
        path = folder / f"{stem if number == 1 else f'{stem} ({number})'}{SUFFIX}"
        if not os.path.lexists(path) or (own and os.path.exists(path) and os.path.samefile(path, own)):
            return path
        number += 1


def _same(one: Path, other: Path) -> bool:
    try:
        return os.path.samefile(one, other)
    except OSError:
        return os.path.normcase(one) == os.path.normcase(other)


def file_identity(path: Path) -> str | None:
    """Volume and file index, which stay with a file through a rename. None where they do not tell
    one file from another for sure: a network drive, FAT and the like, or an index of 0."""
    try:
        if os.name == "nt":
            kernel32 = ctypes.windll.kernel32
            volume = ctypes.create_unicode_buffer(32768)
            system = ctypes.create_unicode_buffer(64)
            if not (kernel32.GetVolumePathNameW(str(path), volume, len(volume))
                    and kernel32.GetDriveTypeW(volume.value) in (2, 3)  # removable or fixed
                    and kernel32.GetVolumeInformationW(volume.value, None, 0, None, None, None,
                                                       system, len(system))
                    and system.value in ("NTFS", "ReFS")):
                return None
        found = os.stat(path)
    except OSError:
        return None
    return f"{found.st_dev}-{found.st_ino}" if found.st_ino else None


def _place(path: Path) -> str:
    """What the page holds to know the file it opened: its path, hashed, and its identity."""
    name = os.path.normcase(str(path)).encode("utf-8", "surrogatepass")
    return f"{hashlib.sha1(name).hexdigest()[:12]}/{file_identity(path) or ''}"


def _same_place(one: str, other: str) -> bool:
    """The same path, or the same file under another name."""
    (path, identity), (path2, identity2) = one.partition("/")[::2], other.partition("/")[::2]
    return path == path2 or bool(identity) and identity == identity2


def unwritable(path: Path) -> str | None:
    """Why the file cannot be replaced, or None. Makes and changes nothing."""
    checks = ((path, 0x2, "the file is read-only"),  # FILE_WRITE_DATA, and FILE_ADD_FILE for the folder
              (path.parent, 0x2, "its folder cannot be written"))
    if os.name != "nt":
        return next((why for each, _, why in checks if not os.access(each, os.W_OK)), None)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.restype = ctypes.c_void_p
    for each, access, why in checks:
        handle = kernel32.CreateFileW(str(each), access, 7, None, 3, 0x02000000, None)  # open existing
        if handle == ctypes.c_void_p(-1).value:
            if ctypes.get_last_error() in (5, 19):  # refused, or write protected; not merely in use
                return why
        else:
            kernel32.CloseHandle(ctypes.c_void_p(handle))
    return None


def _born(path: Path) -> tuple:
    """Sorts an original before its copies, as a copy is a newer file."""
    found = path.stat()
    return getattr(found, "st_birthtime", found.st_ctime), len(path.name), path.name


def _why(problem: OSError) -> str:
    if isinstance(problem, PermissionError):
        return f"the file is read-only or in use ({problem.strerror or problem})"
    return str(problem.strerror or problem)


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
            if _units(str(path)) >= 260:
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
        self.unsaid: dict = {}  # conversion failures that could not even be written down
        self.unnoted: dict = {}  # records that known.json could not be given
        self.progress: dict | None = None  # {"done", "total"} while this process converts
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

    def options(self) -> dict:
        """The person's choices for the program outside its page; what is missing or wrong is as at
        first. Written by the window only: no route or command reaches it."""
        found = _read_object(self.root / "options.json")
        return {key: found[key] if type(found.get(key)) is type(first) else first for key, first in OPTIONS.items()}

    def set_options(self, options: dict) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        _write_json(self.root / "options.json", {key: options[key] for key in OPTIONS})

    def app_ports(self) -> list[int]:
        """The ports a window has written its state for."""
        found = (re.fullmatch(r"app-(\d{1,5})\.json", path.name) for path in self.root.glob("app-*.json"))
        return sorted(int(match.group(1)) for match in found if match)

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
            own.sort(key=lambda path: path.name.lower() != OLD_SKETCHES)  # if one is refused, the rest stay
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

    # ---- sketch files

    @property
    def sketch_folder(self) -> Path:
        return self.root / SKETCHES

    def _records(self) -> dict[str, dict]:
        """known.json: {"<id>": {"path", "file", "holds", "request"}}. OSError if it cannot be read
        just now, and then it must not be written."""
        try:
            data = _retry((self.root / "known.json").read_bytes)
        except FileNotFoundError:
            return {}
        try:
            found = json.loads(data.decode("utf-8"))
        except (ValueError, RecursionError):
            return {}  # damaged from outside, as it is written in one step
        return {key: value for key, value in (found.items() if isinstance(found, dict) else [])
                if ID.fullmatch(key) and isinstance(value, dict) and isinstance(value.get("path"), str)}

    def _all_records(self) -> dict[str, dict]:
        try:
            return {**self._records(), **self.unnoted}
        except OSError:
            return dict(self.unnoted)

    def _record(self, sketch_id: str) -> dict | None:
        if sketch_id in self.unnoted:
            return self.unnoted[sketch_id]
        try:
            return self._records().get(sketch_id)
        except OSError as problem:
            raise StoreError(f"{self.root / 'known.json'} cannot be read just now: {_why(problem)}",
                             503) from None

    def known(self) -> dict[str, Path]:
        """Where each sketch was last seen, by ID: how a file from another folder is found again,
        and how a copy is told from its original."""
        return {key: Path(value["path"]) for key, value in self._all_records().items()}

    def remember(self, sketch_id: str, path: Path, holds: str | None = None,
                 request: str | None = None) -> None:
        """Notes where a sketch is and which file that is. `holds` is the ID inside a copy that could
        not be given the one it is known by; `request`, that this computer asked that question. It
        never fails a save: what cannot be written is kept while the program runs."""
        with self.lock:
            old = self.unnoted.get(sketch_id) or {}
            changes = {"path": str(path), "file": file_identity(path), "holds": holds}
            if request:
                changes["request"] = request
            record = {**old, **changes}
            try:
                self.root.mkdir(parents=True, exist_ok=True)
                with self._only_one("known.lock"):  # other processes read, add and write too
                    found = self._records()
                    record = {**found.get(sketch_id, {}), **old, **changes}
                    record = {key: value for key, value in record.items() if value is not None}
                    if found.get(sketch_id) != record:
                        found[sketch_id] = record
                        _write_json(self.root / "known.json", found)
                self.unnoted.pop(sketch_id, None)
            except OSError:
                self.unnoted[sketch_id] = {key: value for key, value in record.items() if value is not None}

    def peek(self, path: Path) -> tuple[dict, str] | None:
        """sketch.json and its stamp, without the pictures; None for a file that is not readable."""
        try:
            with _archive(path) as archive:
                return _document(path, archive)
        except (OSError, StoreError):
            return None

    def _id_of(self, path: Path) -> str | None:
        found = self.peek(path)
        return found[0]["id"] if found else None

    def _files(self, folder: Path) -> list[Path]:
        return [path for path in folder.glob("*" + SUFFIX) if path.is_file()]

    def find(self, sketch_id: str) -> Path:
        """The file of a sketch, even after a rename in Explorer. 404 if there never was one, 410
        if it has been moved, deleted or replaced. A copy is never taken for a file that is gone:
        only the very same file, by volume and file index, is."""
        check_id(sketch_id)
        record = self._record(sketch_id)
        known, wrong = Path(record["path"]) if record else None, None
        holds = record.get("holds") if record else None
        inner = holds or sketch_id
        if known and known.is_file():
            try:
                with _archive(known) as archive:
                    if _document(known, archive)[0]["id"] == inner:
                        self.remember(sketch_id, known, holds)
                        return known
                wrong = f"The file of this sketch now holds another one:\n{known}"
            except BadSketch as problem:
                wrong = str(problem)
            except OSError as problem:
                raise StoreError(f"{known} cannot be read just now: {_why(problem)}", 503) from None
        if known:
            same = record.get("file")
            folders = dict.fromkeys([known.parent, self.sketch_folder])
            matches = [path for folder in folders for path in self._files(folder)
                       if same and file_identity(path) == same and self._id_of(path) == inner]
        else:  # never seen: whichever file in Sketches has the ID
            matches = [path for path in self._files(self.sketch_folder) if self._id_of(path) == sketch_id]
        if matches:
            best = min(matches, key=_born)
            self.remember(sketch_id, best, holds)
            return best
        if wrong:
            raise StoreError(wrong, 410)
        if known:
            raise StoreError(f"The file of this sketch was moved or deleted:\n{known}", 410)
        raise StoreError("No such sketch", 404)

    def expect(self, sketch_id: str) -> None:
        """load(), for a command that opens a sketch: one that is still to be converted passes."""
        check_id(sketch_id)
        if not any(folder.name == sketch_id for folder in self.old_folders()):
            self.load(sketch_id)

    def load(self, sketch_id: str) -> dict:
        """sketch.json as the page sees it: titled by its file name, with its stamp, `at` (which file
        it is), why it cannot be written (`readonly`) and what had to be repaired."""
        path = self.find(sketch_id)
        with _archive(path) as archive:
            sketch, stamp = _document(path, archive)
        wrong = repair_objects(sketch["pages"])
        repaired = (f"Parts of this sketch file were not as the program writes them. {wrong} "
                    f"{'was' if wrong == 1 else 'were'} repaired or left out.") if wrong else None
        return {**sketch, "id": sketch_id, "title": path.stem, "stamp": stamp, "at": _place(path),
                "readonly": unwritable(path), "repaired": repaired}

    def state(self, sketch_id: str) -> dict:
        """Whether the file is still as it was, and under which name."""
        sketch = self.load(sketch_id)
        return {key: sketch[key] for key in ("title", "stamp", "at")}

    def open_file(self, path: Path | str) -> str:
        """Takes a .sketch file from any folder and answers its ID. A copy of a sketch that is
        still there gets an ID of its own: written into it, or where it cannot be written, only
        noted here."""
        path = Path(os.path.abspath(path))
        if path.suffix.lower() != SUFFIX:
            raise StoreError(f"Not a {SUFFIX} file: {path}")
        with self.lock:
            try:
                sketch, _, pictures = read_file(path)
            except OSError as problem:
                raise StoreError(f"{path} cannot be opened: {_why(problem)}") from None
            sketch_id = sketch["id"]
            records = self._all_records()
            for key, record in records.items():
                if record.get("holds") == sketch_id and _same(Path(record["path"]), path):
                    self.remember(key, path, sketch_id)
                    return key
            owner = Path(records[sketch_id]["path"]) if sketch_id in records else None
            if not (owner and _same(owner, path)):
                others = [each for each in dict.fromkeys([*([owner] if owner else []),
                                                          *self._files(self.sketch_folder)])
                          if not _same(each, path) and each.is_file() and self._id_of(each) == sketch_id]
                owned = owner and any(_same(owner, each) for each in others)
                if others and (owned or min([*others, path], key=_born) != path):
                    inner, sketch_id = sketch_id, self._new_id()
                    holds = inner
                    if not unwritable(path):
                        try:
                            write_file(path, {**sketch, "id": sketch_id}, pictures)
                            holds = None
                        except (OSError, StoreError):
                            pass  # it can still be looked at
                    self.remember(sketch_id, path, holds)
                    return sketch_id
            self.remember(sketch_id, path)
        return sketch_id

    @staticmethod
    def _new_id() -> str:
        return time.strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(2)

    def reserve(self) -> dict:
        """An ID for a new sketch. No file is made until there is a page or a note to save."""
        return {"id": self._new_id(), "revision": 0}

    def create(self, title: str, ask: dict | None = None,
               pictures: list[tuple] | None = None, captures: list[str] | None = None) -> dict:
        """A new sketch file with one page per (name, picture) or (name, picture, note).
        None for pictures means no pages. `captures` are what an AI asks the person to capture."""
        if not isinstance(title, str):
            raise StoreError("'title' must be text")
        asked = [check_note(text).strip() for text in captures or []]
        if len(asked) > MOST_CAPTURES or not all(asked):
            raise StoreError(f"Ask for at most {MOST_CAPTURES} captures, each with some text")
        sizes = [image_size(data) for _, data, *_ in pictures or []]
        notes = [check_note(note[0]) if note and note[0] is not None else None
                 for _, _, *note in pictures or []]
        used = {}
        for _, data, *_ in pictures or []:
            if len(data) > MAX_BYTES:
                raise StoreError("The picture is larger than 32 MB")
            used[picture_name(data)] = data
        pages = [_page(i + 1, name, sizes[i], picture_name(data))
                 for i, (name, data, *_) in enumerate(pictures or [])]
        for page, note in zip(pages, notes):
            if note is not None:
                page["note"] = note
        if pictures == []:
            pages = [_page(1, "Page 1", BLANK_SIZE, None)]
        stamp = now()
        sketch = {"id": self._new_id(), "title": title.strip() or UNTITLED, "created": stamp,
                  "updated": stamp, "revision": 1, "notes": "", "ask": ask, "pages": pages}
        if asked:
            sketch["captures"] = [{"id": f"c{i + 1}", "text": text} for i, text in enumerate(asked)]
        self.sketch_folder.mkdir(parents=True, exist_ok=True)
        path = self._add_file(sketch, used, _request(sketch))
        return {**sketch, "title": path.stem}

    def _add_file(self, sketch: dict, pictures: dict[str, bytes], request: str | None = None) -> Path:
        """A new file for the sketch in Sketches, named by its title."""
        while True:
            path = free_path(self.sketch_folder, sketch["title"])
            try:
                write_file(path, {**sketch, "title": path.stem}, pictures, new=True)
            except FileExistsError:
                continue  # made just now by someone else
            self.remember(sketch["id"], path, request=request)
            return path

    def _unsaved(self, sketch_id: str) -> Path:
        """Where pictures that are in no file wait: new ones, and ones a save took out, which undo
        can bring back."""
        return self.root / UNSAVED / check_id(sketch_id)

    def _keep(self, sketch_id: str, name: str, data: bytes) -> None:
        folder = self._unsaved(sketch_id)
        folder.mkdir(parents=True, exist_ok=True)
        _write(folder / name, data)

    def add_image(self, sketch_id: str, data: bytes) -> str:
        if len(data) > MAX_BYTES:
            raise StoreError("The picture is larger than 32 MB")
        name = picture_name(data)
        try:
            with self.lock:
                self._keep(sketch_id, name, data)
        except OSError as problem:
            raise StoreError(f"A picture could not be saved: {_why(problem)}", 507) from None
        return name

    def _waiting(self, sketch_id: str, name: str) -> bytes | None:
        """A picture from Unsaved, if it is there and still is what its name says."""
        try:
            data = (self._unsaved(sketch_id) / name).read_bytes()
            return data if picture_name(data) == name else None
        except (FileNotFoundError, StoreError):
            return None

    def picture(self, sketch_id: str, name: str) -> bytes:
        """The one in the file, which is checked, before the one waiting."""
        check_image_name(name)
        refused = StoreError("No such picture", 404)
        try:
            with _archive(self.find(sketch_id)) as archive:
                if f"images/{name}" in archive.namelist():
                    data = _entry(archive, f"images/{name}")
                    if picture_name(data) == name:
                        return data
        except StoreError as problem:
            refused = problem
        data = self._waiting(sketch_id, name)
        if data is None:
            raise refused
        return data

    def save(self, sketch_id: str, body: dict) -> dict:
        """Saves what the page holds, renaming the file if the title was changed there. `named` is
        the title the page was last told: a file renamed in Explorer since keeps its new name. `at`
        is which file the page opened: nothing is saved into another one."""
        title, notes, pages = body.get("title"), body.get("notes"), body.get("pages")
        named, revision, stamp = body.get("named"), body.get("revision"), body.get("stamp")
        at = body.get("at")
        # Asked for once something was hidden: no copy of a picture that is not in the file stays.
        scrub = body.get("scrub") is True
        if not isinstance(title, str) or not isinstance(notes, str):
            raise StoreError("'title' and 'notes' must be text")
        _check_pages(pages)
        try:
            with self.lock:
                if revision == 0 and type(revision) is int:
                    made = self._save_first(sketch_id, title, notes, pages)
                    if scrub:
                        self._scrub(sketch_id)
                    return made
                path = self.find(sketch_id)
                if isinstance(at, str) and not _same_place(at, _place(path)):
                    raise StoreError(f"The file you opened is gone, and the sketch is now known as "
                                     f"another file:\n{path}", 410)
                why = unwritable(path)
                if why:
                    raise StoreError(f"The sketch could not be saved: {why}.", 507)
                sketch, current, old = read_file(path)
                if type(revision) is not int or revision != sketch["revision"] or stamp not in (None, current):
                    raise StoreError("The sketch has changed since it was opened", 409)
                keep = title in (named, path.stem)
                target = path if keep else free_path(path.parent, title, path)
                sketch.update(id=sketch_id, title=target.stem, notes=notes, pages=pages,
                              revision=revision + 1, updated=now())
                used = {}
                for name in _references(pages):
                    data = old.get(name) or self._waiting(sketch_id, name)
                    if data is None:
                        raise StoreError("A picture of the sketch is missing or damaged")
                    used[name] = data
                for name in () if scrub else old.keys() - used.keys():
                    self._keep(sketch_id, name, old[name])  # before it leaves the file
                stamp = write_file(target, sketch, used, moved_from=path)
                self.remember(sketch_id, target)
                self._drop(sketch_id, used)
                if scrub:
                    self._scrub(sketch_id)
        except OSError as problem:
            raise StoreError(f"The sketch could not be saved: {_why(problem)}", 507) from None
        return {**sketch, "stamp": stamp, "at": _place(target)}

    def save_copy(self, path: Path | str, work: dict, pictures: dict[str, bytes]) -> Path:
        """A .sketch file of what the window holds, where the person chose: for when nothing can be
        written in the data folder. `pictures` go by the names the pages use. Replaces no file."""
        title, notes, pages = work.get("title"), work.get("notes"), work.get("pages")
        if not isinstance(title, str) or not isinstance(notes, str):
            raise StoreError("'title' and 'notes' must be text")
        names = {key: picture_name(data) for key, data in pictures.items()}
        if any(len(data) > MAX_BYTES for data in pictures.values()):
            raise StoreError("A picture is larger than 32 MB")
        try:
            for page in pages:
                for layer in page["layers"]:
                    if layer.get("image") is not None:
                        layer["image"] = names[layer["image"]]
                    for each in layer["objects"]:
                        if each.get("type") == "image":
                            each["image"] = names[each["image"]]
        except (KeyError, TypeError, AttributeError):
            raise StoreError("A picture of the sketch is missing") from None
        _check_pages(pages)
        used = {name: data for data in pictures.values()
                if (name := picture_name(data)) in _references(pages)}
        path = Path(os.path.abspath(path))
        stem = path.name[:-len(SUFFIX)] if path.name.lower().endswith(SUFFIX) else path.name
        target, stamp = free_path(path.parent, stem), now()
        sketch = {"id": self._new_id(), "title": target.stem, "created": stamp, "updated": stamp,
                  "revision": 1, "notes": notes, "ask": None, "pages": pages}
        try:
            write_file(target, sketch, used, new=True)
        except OSError as problem:
            raise StoreError(f"The copy could not be saved: {_why(problem)}", 507) from None
        return target

    def _save_first(self, sketch_id: str, title: str, notes: str, pages: list) -> dict:
        try:
            self.find(sketch_id)
        except StoreError as problem:
            if problem.status != 404:
                raise
        else:
            raise StoreError("The sketch has changed since it was opened", 409)
        if not pages and not notes.strip():
            return {"revision": 0, "updated": None, "title": title, "stamp": None}
        used = {}
        for name in _references(pages):
            used[name] = self._waiting(sketch_id, name)
            if used[name] is None:
                raise StoreError("A picture of the sketch is missing or damaged")
        stamp = now()
        sketch = {"id": sketch_id, "title": title.strip() or UNTITLED, "created": stamp,
                  "updated": stamp, "revision": 1, "notes": notes, "ask": None, "pages": pages}
        self.sketch_folder.mkdir(parents=True, exist_ok=True)
        path = self._add_file(sketch, used)
        self._drop(sketch_id, used)
        return self.load(sketch_id)

    def _drop(self, sketch_id: str, names) -> None:
        """Forgets the waiting copies of pictures that are in the file now."""
        for name in names:
            with contextlib.suppress(OSError):
                (self._unsaved(sketch_id) / name).unlink()

    def _scrub(self, sketch_id: str) -> None:
        """Takes away every waiting picture of the sketch, as one may show what has been hidden."""
        for path in self._unsaved(sketch_id).glob("*"):
            with contextlib.suppress(OSError):  # the next save tries again
                _retry(lambda: path.unlink(missing_ok=True))

    def tidy(self) -> None:
        """Takes away what a save that was cut off left, and pictures long out of any file."""
        old = [(path, 3600) for path in self.sketch_folder.glob(".sketch-*.tmp")]
        old += [(path, UNSAVED_SECONDS) for path in (self.root / UNSAVED).glob("*/*")]
        for path, age in old:
            with contextlib.suppress(OSError):
                if time.time() - path.stat().st_mtime > age:
                    path.unlink()
                    if path.parent.parent.name == UNSAVED:
                        path.parent.rmdir()  # once it is empty
        self.tidy_starts()

    # ---- sends

    def sent_ids(self) -> list[str]:
        return [path.name for path in (self.root / SENT).glob("*") if ID.fullmatch(path.name)]

    def sends(self, sketch_id: str) -> list[tuple[int, Path, dict]]:
        """Finished sends, oldest first: send.json is written last."""
        found = []
        for folder in (self.root / SENT / check_id(sketch_id)).glob("*"):
            if folder.name.isdecimal() and (folder / "send.json").is_file():
                found.append((int(folder.name), folder, _read_json(folder / "send.json")))
        return sorted(found, key=lambda send: send[0])

    def _sent_pictures(self, sketch_id: str, page_id: str):
        """(number, folder, send.json, the page's entry, its picture files) for each finished send
        that still holds pictures of the page. Only plain files in a plain folder count."""
        check_id(page_id)
        for number, folder, record in self.sends(sketch_id):
            if is_link(folder) or not isinstance(record, dict):
                continue
            for page in record.get("pages") or []:
                if not isinstance(page, dict) or page.get("id") != page_id:
                    continue
                named = [page.get("drawn"), page.get("original"),
                         *(each.get("file") for each in page.get("closeups") or [])]
                files = {name for name in named if isinstance(name, str) and SENT_PICTURE.fullmatch(name)
                         and (folder / name).is_file()}
                if files:
                    yield number, folder, record, page, files

    def sent_of(self, sketch_id: str, page_id: str) -> list[int]:
        """The sends that still hold pictures of the page."""
        return sorted({number for number, *_ in self._sent_pictures(sketch_id, page_id)})

    def remove_sent(self, sketch_id: str, page_id: str) -> list[int]:
        """Takes the pictures of the page out of this program's Sent folder; each brief then says so."""
        removed = set()
        with self.lock:
            for number, folder, record, page, files in list(self._sent_pictures(sketch_id, page_id)):
                try:
                    for name in files:
                        _retry(lambda: (folder / name).unlink(missing_ok=True))
                    _write(folder / "brief.md", _without(self.brief(folder), files).encode("utf-8", "replace"))
                    for key in ("drawn", "original", "closeups"):
                        page.pop(key, None)
                    page["removed"] = True
                    _write_json(folder / "send.json", record)
                except OSError as problem:
                    raise StoreError(f"Not all pictures of send {number} could be removed: {_why(problem)}",
                                     507) from None
                removed.add(number)
        return sorted(removed)

    @staticmethod
    def is_read(folder: Path) -> bool:
        return (folder / "read").exists()

    @staticmethod
    def brief(folder: Path) -> str:
        """The text of a send's brief.md, naming its pictures where they are now: the data
        folder may have been renamed or converted since it was written."""
        lines = plain((folder / "brief.md").read_text(encoding="utf-8")).split("\n")
        for i, line in enumerate(lines):
            kind, found, path = line.partition(": ")
            if found and kind in PICTURE_LINES:
                lines[i] = f"{kind}: {folder / Path(path).name}"
        return "\n".join(lines)

    @staticmethod
    def mark_read(folder: Path) -> None:
        (folder / "read").touch()

    def summaries(self) -> list[dict]:
        """The sketches in Sketches and those opened from elsewhere, newest first. `unread` is
        about the latest send."""
        files = self._files(self.sketch_folder)
        files += [path for path in self.known().values()
                  if path.is_file() and not any(_same(path, each) for each in files)]
        aliases = {(os.path.normcase(record["path"]), record["holds"]): key
                   for key, record in self._all_records().items() if record.get("holds")}
        found = []
        for path in files:
            peeked = self.peek(path)
            if not peeked:
                continue  # one damaged sketch must not hide the others
            sketch = peeked[0]
            sketch["id"] = aliases.get((os.path.normcase(str(path)), sketch["id"]), sketch["id"])
            try:
                sends = self.sends(sketch["id"])
            except (OSError, ValueError):
                sends = []
            found.append({"id": sketch["id"], "title": path.stem, "file": str(path),
                          "updated": sketch["updated"], "pages": len(sketch["pages"]),
                          "sends": len(sends),
                          "asking": bool(sketch["ask"]) and not sketch["ask"]["answered"],
                          "unread": bool(sends) and not self.is_read(sends[-1][1])})
        return sorted(found, key=lambda item: item["updated"], reverse=True)

    # ---- converting the folders of versions before 2.0.0

    def old_folders(self) -> list[Path]:
        """Sketches still kept as a folder each."""
        tops = [self.sketch_folder]
        old = self.root / OLD_SKETCHES
        if old.is_dir() and not (tops[0].is_dir() and os.path.samefile(old, tops[0])):
            tops.append(old)  # where the two names are two folders
        return sorted((path for top in tops if top.is_dir() for path in top.iterdir()
                       if ID.fullmatch(path.name) and not is_link(path) and (path / "sketch.json").is_file()),
                      key=lambda path: path.name)

    @contextlib.contextmanager
    def _only_one(self, name: str, seconds: float | None = None):
        """Keeps two processes out of the same work. The lock ends with the process. With `seconds`,
        TimeoutError after that long."""
        with open(self.root / name, "a+b") as file:
            if os.name == "nt":
                import msvcrt

                file.seek(0)
                deadline = None if seconds is None else time.monotonic() + seconds
                while True:
                    try:
                        msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
                        break
                    except OSError:
                        if deadline is not None and time.monotonic() >= deadline:
                            raise TimeoutError(f"{name} is in use") from None
                        time.sleep(0.02)
            else:
                import fcntl

                fcntl.flock(file, fcntl.LOCK_EX)
            try:
                yield
            finally:
                if os.name == "nt":
                    file.seek(0)
                    msvcrt.locking(file.fileno(), msvcrt.LK_UNLCK, 1)

    def convert_old(self) -> None:
        """Makes a .sketch file of every sketch folder of an earlier version, then moves the folder
        whole into Old format. Nothing is deleted. One that fails stays where it is and is noted
        for the window; cut off at any point, the next run finishes it."""
        try:
            folders = self.old_folders()
            if folders:
                self.progress = self.progress or {"done": 0, "total": len(folders)}
                self._convert_all()
        except OSError as problem:  # such as a full disk: the program must still open
            why = _why(problem)
            self.unsaid[str(self.sketch_folder)] = {"why": why, "told": False}
            self.log(f"Not converted: {why}\n")
        finally:
            self.progress = None

    def convert_in_background(self, then=None) -> None:
        """convert_old() on a thread of its own, with converting() answering at once."""
        try:
            total = len(self.old_folders())
        except OSError:
            total = 1  # convert_old() says why
        if not total:
            return
        self.progress = {"done": 0, "total": total}

        def work() -> None:
            self.convert_old()
            if then:
                then()

        threading.Thread(target=work, daemon=True).start()

    def converting(self) -> dict | None:
        """{"done", "total"} while this process converts, or waits for another one that does."""
        mine = self.progress
        if mine is None:
            return None
        found = _read_object(self.root / "converting.json")
        return found if all(type(found.get(key)) is int for key in ("done", "total")) else mine

    def _convert_all(self) -> None:
        with self._only_one("convert.lock"):
            with self.lock:
                with contextlib.suppress(OSError):
                    if OLD_SKETCHES in os.listdir(self.root):
                        os.rename(self.root / OLD_SKETCHES, self.sketch_folder)  # the name's case
                self.sketch_folder.mkdir(exist_ok=True)
                state = self._conversions()
                folders = self.old_folders()
                # Which files have which ID, read once and added to.
                made: dict[str, list[Path]] = {}
                if folders:
                    for path in dict.fromkeys([*self._files(self.sketch_folder), *self.known().values()]):
                        if path.is_file() and (found := self._id_of(path)):
                            made.setdefault(found, []).append(path)
            for done, folder in enumerate(folders):
                self.progress = {"done": done, "total": len(folders)}
                with contextlib.suppress(OSError):
                    _write_json(self.root / "converting.json", self.progress)
                with self.lock:  # not held from one to the next, so the window is answered
                    try:
                        self._convert(folder, state, made)
                        state["failed"].pop(str(folder), None)
                    except (StoreError, OSError, ValueError, KeyError, TypeError, RecursionError) as problem:
                        why = _why(problem) if isinstance(problem, OSError) else str(problem)
                        if isinstance(problem, FileNotFoundError):
                            why = f"a file is missing: {problem.filename}"
                        state["failed"].setdefault(str(folder), {"told": False})["why"] = why
                        self.log(f"Not converted: {folder}: {why}\n")
                    try:
                        _write_json(self.root / "converted.json", state)
                    except OSError:
                        self.unsaid.update(state["failed"])
            with contextlib.suppress(OSError):
                (self.root / "converting.json").unlink(missing_ok=True)

    def _conversions(self) -> dict:
        found = _read_object(self.root / "converted.json")
        return {key: found[key] if isinstance(found.get(key), dict) else {} for key in ("done", "failed")}

    def _convert(self, folder: Path, state: dict, made_files: dict[str, list[Path]]) -> None:
        sketch_id = folder.name
        raw = (folder / "sketch.json").read_bytes()
        sketch = json.loads(raw.decode("utf-8"))
        if isinstance(sketch, dict):
            sketch["id"] = sketch_id  # the folder's name is what the old commands used
        _check_sketch(sketch)
        pictures = {name: (folder / "images" / name).read_bytes() for name in _references(sketch["pages"])}
        # Made before, if the run was cut off or the folder could not be moved then?
        mine = [path for path in made_files.get(sketch_id, []) if path.is_file()]
        same = [path for path in mine if self._holds(path, sketch, pictures)]
        record = state["done"].get(sketch_id) or {}
        made = Path(record["file"]) if record.get("stamp") == _stamp(raw) else None
        if same:
            path = same[0]
        elif made and (mine or made.exists()):
            path = (mine or [made])[0]  # worked on since it was converted, or held just now
        else:
            path = free_path(self.sketch_folder, sketch["title"])
            write_file(path, sketch, pictures, new=True)
            made_files.setdefault(sketch_id, []).append(path)
            if not self._holds(path, sketch, pictures):
                path.unlink()  # made just now, and the folder is still whole
                raise StoreError("The new file does not hold the same as the folder")
        # A folder in the data folder was made here, and so was its question.
        self.remember(sketch_id, path, request=_request(sketch))
        state["done"][sketch_id] = {"stamp": _stamp(raw), "file": str(path)}
        _write_json(self.root / "converted.json", state)
        self._copy_sends(folder / "sent", self.root / SENT / sketch_id)
        kept = self.root / OLD_FORMAT
        kept.mkdir(exist_ok=True)
        target, number = kept / sketch_id, 1
        while os.path.lexists(target):
            number += 1
            target = kept / f"{sketch_id} ({number})"
        _retry(lambda: os.rename(folder, target))

    @staticmethod
    def _holds(path: Path, sketch: dict, pictures: dict[str, bytes]) -> bool:
        """Every field of sketch.json and every picture, byte for byte."""
        try:
            found, _, held = read_file(path)
        except (OSError, StoreError):
            return False
        return found == sketch and held == pictures

    @staticmethod
    def _copy_sends(source: Path, target: Path) -> None:
        if not source.is_dir():
            return
        # send.json last: a send without it is one that was cut off.
        for path in sorted(_contents(source), key=lambda each: (each.name == "send.json", str(each))):
            copy = target / path.relative_to(source)
            if is_link(path):
                continue
            if path.is_dir():
                copy.mkdir(parents=True, exist_ok=True)
                continue
            data = path.read_bytes()
            if copy.is_file() and copy.read_bytes() != data and (copy.parent / "send.json").is_file():
                raise StoreError(f"A different send is already at {copy.parent}")
            copy.parent.mkdir(parents=True, exist_ok=True)
            _write(copy, data)
            if copy.read_bytes() != data:
                raise StoreError(f"{copy} was not copied whole")

    def notices(self) -> list[str]:
        """What could not be converted and has not been said yet."""
        failed = {**self._conversions()["failed"], **self.unsaid}
        return [f"{folder}\n({found.get('why')})" for folder, found in failed.items() if not found.get("told")]

    def told(self) -> None:
        with self.lock:
            self.unsaid.clear()
            state = self._conversions()
            for found in state["failed"].values():
                found["told"] = True
            if state["failed"]:
                _write_json(self.root / "converted.json", state)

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
                if _fresh(path.stat().st_mtime, STALE_SECONDS):
                    found.append(_read_json(path))
            except (OSError, ValueError):
                continue
        return found

    # ---- Claude sessions that joined, each with the one hook process that waits for it

    def _session(self, session_id: str) -> Path:
        return self.root / SESSIONS / f"{check_id(session_id)}.json"

    def register_session(self, session_id: str, record: dict) -> None:
        """Takes the place of the session's earlier waiter: only the token written last is kept."""
        path = self._session(session_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        with self._only_one("line.lock"):
            _write_json(path, record)

    def keep_session(self, session_id: str, token: str) -> bool:
        """Shows the waiter is alive. False once another took its place or the registration is
        gone. Never makes the file again."""
        path = self._session(session_id)
        if _read_object(path).get("waiter") != token:
            return False
        try:
            if not _fresh(path.stat().st_mtime, TOUCH_SECONDS):
                _retry(lambda: os.utime(path))
        except FileNotFoundError:
            return False
        return True

    def end_session(self, session_id: str, cleared: bool = False) -> None:
        """After /clear, notes which Claude process the session was in, for the one that follows."""
        path = self._session(session_id)
        if not path.is_file():
            return
        with self._only_one("line.lock"):
            record = _read_object(path)
            if cleared and type(record.get("claude")) is int:
                _write_json(path.with_name(f"{record['claude']}.cleared"), {
                    "session": session_id, "born": record.get("born"), "at": time.time()})
            _retry(lambda: path.unlink(missing_ok=True))

    def follow_clear(self, claude: int, born: float, session_id: str) -> None:
        """Gives the sends of the session that this Claude process cleared to the one it started.
        Only that process, by its ID and start, and only just after: never a guess."""
        mark = self.root / SESSIONS / f"{claude}.cleared"
        if not mark.is_file():
            return
        with self._only_one("line.lock"):
            found = _read_object(mark)
            mark.unlink(missing_ok=True)
            old, at = found.get("session"), found.get("at")
            if (found.get("born") != born or type(at) is not float or not _fresh(at, CLEAR_SECONDS)
                    or not ID.fullmatch(str(old)) or old == session_id):
                return
            for path, entry in self.line():
                if entry["session"] == old:
                    entry.pop("transcript", None)  # it has a new one
                    _write_json(path, {**entry, "session": check_id(session_id)})
            _write_json(mark.with_name(f"{old}.moved"), {"to": session_id})

    def moved_sessions(self) -> dict[str, str]:
        """Which session took the place of which at a /clear, so that a choice can follow."""
        found = {}
        for path in (self.root / SESSIONS).glob("*.moved"):
            with contextlib.suppress(OSError):
                if not _fresh(path.stat().st_mtime, MOVED_SECONDS):
                    path.unlink(missing_ok=True)
                    continue
                to = _read_object(path).get("to")
                if ID.fullmatch(path.stem) and ID.fullmatch(str(to)):
                    found[path.stem] = to
        return found

    def remove_sessions(self) -> None:
        for pattern in ("*.json", "*.cleared"):
            for path in (self.root / SESSIONS).glob(pattern):
                _retry(lambda: path.unlink(missing_ok=True))

    def sessions(self) -> dict[str, dict]:
        """The joined sessions whose Claude process still runs, by ID. `waiting` is whether a hook
        process waits for it now. The others are taken away, as Claude may be closed hard."""
        found = {}
        for path in sorted((self.root / SESSIONS).glob("*.json")):
            if not ID.fullmatch(path.stem):
                continue
            record = _read_object(path)
            try:
                waiting = _fresh(path.stat().st_mtime, SESSION_STALE_SECONDS)
            except OSError:
                continue
            if not record or process_born(record.get("claude")) != record.get("born"):
                with contextlib.suppress(OSError):
                    with self._only_one("line.lock"):
                        if _read_object(path) == record:  # not registered anew meanwhile
                            path.unlink(missing_ok=True)
                continue
            found[path.stem] = {**record, "waiting": waiting}
        return found

    def close_to_hooks(self, closed: bool) -> None:
        """While closed, no hook starts to wait: the program's files are about to be replaced."""
        path = self.root / "closed.json"
        if not closed:
            _retry(lambda: path.unlink(missing_ok=True))
        elif self.root.is_dir():
            _write_json(path, {"closed": time.time()})

    def closed_to_hooks(self) -> bool:
        found = _read_object(self.root / "closed.json").get("closed")
        return type(found) is float and _fresh(found, CLOSED_SECONDS)

    # ---- new Claude sessions: one file for each link, until a week has passed

    def _start(self, ref: str) -> Path:
        return self.root / STARTS / f"{check_id(ref.lower())}.json"

    def add_start(self, entry: dict) -> None:
        """Written before send.json and before the link is opened."""
        path = self._start(entry["ref"])
        path.parent.mkdir(parents=True, exist_ok=True)
        self.tidy_starts()
        with self._only_one("line.lock"):
            _write_json(path, entry)

    def start(self, ref: object) -> dict | None:
        """A start of the last week: {"ref", "sketch", "send", "name", "folder", "seen", "at"}, and
        "used" once a session's first prompt carried it, with that "session". One that starts by
        itself also has "auto", "remote", "launched", and "pid" and "born" of its process, or
        "failed"."""
        if not isinstance(ref, str) or not ID.fullmatch(ref.lower()):
            return None
        entry = _read_object(self._start(ref))
        if (entry.get("ref") != ref or type(entry.get("at")) is not float
                or not _fresh(entry["at"], START_SECONDS) or type(entry.get("send")) is not int
                or not ID.fullmatch(str(entry.get("sketch")))):
            return None
        return entry

    @contextlib.contextmanager
    def held_start(self, ref: object):
        """The start or None, with the lock held, for a change that must not be made twice."""
        with self._only_one("line.lock"):
            yield self.start(ref)

    def save_start(self, entry: dict) -> None:
        """Only while held_start holds the lock."""
        _write_json(self._start(entry["ref"]), entry)

    def unjoined_start(self, connected: bool) -> bool:
        """Whether the session that was started last, by itself, may still join: it runs and its
        first prompt has not been seen, which only a connection can see."""
        entries = [self.start(_read_object(path).get("ref")) for path in (self.root / STARTS).glob("*.json")]
        last = max((entry for entry in entries if entry and entry.get("auto")
                    and type(entry.get("launched")) is float), key=lambda entry: entry["launched"], default=None)
        return bool(last and "used" not in last and connected and last.get("seen")
                    and _launch(last, True) in ("launching", "asking"))

    def use_start(self, ref: str, session_id: object = None) -> dict | None:
        """The start, if this is the first prompt to carry its reference: its send is then delivered."""
        if not self._start(ref).is_file():
            return None
        with self._only_one("line.lock", PROMPT_LOCK_SECONDS):
            entry = self.start(ref)
            if not entry or "used" in entry or not (self.send_folder(entry) / "send.json").is_file():
                return None
            folder = self.send_folder(entry)
            (folder / "delivered").touch()
            self.mark_read(folder)
            session = {"session": session_id} if isinstance(session_id, str) and ID.fullmatch(session_id) else {}
            _write_json(self._start(ref), {**entry, **session, "used": time.time()})
        return entry

    def drop_start(self, ref: str) -> None:
        with contextlib.suppress(OSError):
            self._start(ref).unlink()

    def tidy_starts(self) -> None:
        for path in (self.root / STARTS).glob("*.json"):
            with contextlib.suppress(OSError):
                if not _fresh(path.stat().st_mtime, START_SECONDS):
                    path.unlink()

    def clear_starts(self) -> None:
        for path in (self.root / STARTS).glob("*.json"):
            _retry(lambda: path.unlink(missing_ok=True))
        with contextlib.suppress(OSError):
            (self.root / STARTS).rmdir()

    def projects(self) -> list[str]:
        """The folders last used for a new session, newest first."""
        found = _read_object(self.root / "projects.json").get("projects")
        return [each for each in found if isinstance(each, str)][:MOST_PROJECTS] \
            if isinstance(found, list) else []

    def add_project(self, folder: str) -> None:
        with self.lock:
            others = [each for each in self.projects() if os.path.normcase(each) != os.path.normcase(folder)]
            _write_json(self.root / "projects.json", {"projects": [folder, *others][:MOST_PROJECTS]})

    # ---- the line of sends for Claude sessions
    #
    # One file for each send that is not yet proven delivered. It is "waiting" or "taken", and every
    # change is one atomic write under line.lock, so a crash at any point leaves it in one of the two.
    # The entry is written before send.json, and holds what that will say.

    def queue(self, session_id: str, sketch_id: str, title: str, record: dict) -> None:
        folder = self.root / LINE
        folder.mkdir(parents=True, exist_ok=True)
        with self._only_one("line.lock"):
            _write_json(folder / f"{check_id(record['ref'].lower())}.json", {
                "session": check_id(session_id), "ref": record["ref"], "sketch": check_id(sketch_id),
                "send": record["send"], "title": title, "record": record, "queued": time.time_ns(),
                "state": "waiting", "tries": 0})

    def line(self) -> list[tuple[Path, dict]]:
        """The sends not yet proven delivered, oldest first."""
        found = []
        for path in (self.root / LINE).glob("*.json"):
            entry = _read_object(path)
            if (ID.fullmatch(str(entry.get("session"))) and ID.fullmatch(str(entry.get("sketch")))
                    and type(entry.get("send")) is int and type(entry.get("queued")) is int
                    and isinstance(entry.get("ref"), str) and type(entry.get("tries")) is int
                    and entry.get("state") in ("waiting", "taken")):
                found.append((path, entry))
        return sorted(found, key=lambda each: (each[1]["queued"], each[0].name))

    def send_folder(self, entry: dict) -> Path:
        return self.root / SENT / entry["sketch"] / str(entry["send"])

    def _settle(self, path: Path, entry: dict, transcript: str | None) -> dict | None:
        """Brings one entry up to date, under line.lock. None if it is not, or not yet, one to act on.
        It leaves the line once the transcript shows that Claude has it in front of it."""
        folder = self.send_folder(entry)
        if ((folder / "delivered").exists() or (folder / "cancelled").exists()
                or not (folder / "brief.md").is_file()):
            path.unlink(missing_ok=True)
            return None
        if not (folder / "send.json").is_file():
            if _fresh(entry["queued"] / 1e9, COMPLETE_SECONDS) or not isinstance(entry.get("record"), dict):
                return None  # still being saved
            _write_json(folder / "send.json", entry["record"])  # cut off just before this
        if not entry["tries"]:
            return entry
        before = dict(entry)
        transcript = transcript or entry.get("transcript")
        if transcript:
            if transcript != entry.get("transcript"):
                entry.update(transcript=transcript, scanned=0)
            delivered, queued, limit, entry["scanned"] = _find_in(transcript, entry["ref"],
                                                                  entry.get("scanned", 0))
            if delivered:
                (folder / "delivered").touch()
                self.mark_read(folder)
                path.unlink(missing_ok=True)
                return None
            if queued and entry["state"] == "taken":
                entry["enqueued"] = True  # Claude holds it: it must not be sent again
            if limit:
                entry["limit"] = True
        if entry["state"] == "taken":
            if entry.get("enqueued"):
                # What Claude holds is lost with its process.
                if "claude" in entry and process_born(entry["claude"]) != entry.get("born"):
                    entry["state"] = "waiting"
                    entry.pop("enqueued")
                    entry.pop("limit", None)
            elif not _fresh(entry.get("taken", 0), RECEIVE_SECONDS):
                entry["state"] = "waiting"
        if entry != before:
            _write_json(path, entry)
        return entry

    def settle(self) -> None:
        """Looks for proof of what was taken, and puts back what has waited too long for it."""
        if not self.line():
            return
        with self._only_one("line.lock"):
            for path, entry in self.line():
                record = _read_object(self._session(entry["session"]))
                self._settle(path, entry, record.get("transcript"))

    def take(self, session_id: str, token: str, armed: float, busy: bool = False) -> dict | None:
        """The next send for the session, now marked as taken by this waiter, or None. One at a time:
        nothing is taken while an earlier one may still be on its way. While the session is busy
        nothing is taken, but proof is still looked for."""
        if not any(entry["session"] == session_id for _, entry in self.line()):
            return None
        with self._only_one("line.lock"):
            record = _read_object(self._session(session_id))
            if record.get("waiter") != token:
                return None
            mine = []
            for path, entry in self.line():
                if entry["session"] == session_id:
                    entry = self._settle(path, entry, record.get("transcript"))
                    if entry:
                        mine.append((path, entry))
            if busy or any(entry["state"] == "taken" for _, entry in mine):
                return None
            path, entry = next((each for each in mine if each[1]["tries"] < MOST_TRIES
                                and _fresh(each[1]["queued"] / 1e9, OLD_SECONDS)), (None, None))
            if entry is None:
                return None
            if entry["tries"]:
                if _fresh(armed, ARMED_SECONDS):
                    return None
                if entry["tries"] >= SOON_TRIES and _fresh(entry.get("taken", 0), LATER_SECONDS):
                    return None
            else:  # proof can only come after this
                transcript = record.get("transcript")
                with contextlib.suppress(OSError, TypeError):
                    entry.update(transcript=transcript, scanned=os.path.getsize(transcript))
            entry.update(state="taken", taken=time.time(), tries=entry["tries"] + 1,
                         claude=record.get("claude"), born=record.get("born"))
            _write_json(path, entry)
            return entry

    def _states(self, unattended: set[str]) -> list[tuple[dict, str]]:
        """Each entry of the line, with how far it got: "waiting" for its turn, "sent", "held" (Claude
        keeps it for the person's next prompt), "missed" (not picked up, back in the line), or "old"
        (waiting for the person). `unattended` are sessions that are idle with no waiter, which pick
        nothing up by themselves."""
        entries = [entry for _, entry in self.line()]
        holding = {entry["session"] for entry in entries if entry["state"] == "taken"}
        found = []
        for entry in entries:
            if entry["state"] == "taken":
                held = entry.get("enqueued") and (
                    entry.get("limit") or not _fresh(entry.get("taken", 0), RECEIVE_SECONDS))
                state = "held" if held else "sent"
            elif not _fresh(entry["queued"] / 1e9, OLD_SECONDS):
                state = "old"
            elif entry["tries"] or (entry["session"] in unattended and entry["session"] not in holding
                                    and not _fresh(entry["queued"] / 1e9, RECEIVE_SECONDS)):
                state = "missed"
            else:
                state = "waiting"
            found.append((entry, state))
        return found

    @staticmethod
    def paste_line(folder: Path) -> str:
        """For any agent that can read files."""
        return ("I drew on a sketch for you. Read this file and the pictures beside it, "
                f"then do what it asks: {folder / 'brief.md'}")

    def delivery(self, sketch_id: str, unattended: set[str] = frozenset(),
                 connected: bool = False) -> dict[str, dict]:
        """How far each send of the sketch to a Claude session got, by send number: as _states,
        or "delivered" or "cancelled". For a send to a new Claude session: "started", with its
        "session"; with its start gone, "lapsed"; and else, for one that starts by itself, as
        _launch, and for one by link "starting" while its first prompt would be recognized (it was
        made while connected, and `connected` says that the program still is), else "opened"."""
        found = {}
        for number, folder, send in self.sends(sketch_id):
            if send.get("start"):
                entry = self.start(send["start"])
                known = connected and entry and entry.get("seen")
                state = ("started" if (folder / "delivered").exists() else "lapsed" if not entry
                         else _launch(entry, known) if entry.get("auto")
                         else "starting" if known else "opened")
                found[str(number)] = {"state": state, "start": send["start"], "paste": self.paste_line(folder)}
                if state == "started" and entry:
                    if entry.get("session"):
                        found[str(number)]["session"] = entry["session"]
                    if entry.get("auto") and runs(entry):  # it may stand at a question in its window
                        found[str(number)]["window"] = True
                if state == "ended" and (entry.get("failed") or "launched" not in entry):
                    found[str(number)]["failed"] = True  # no second session can come of trying again
            for state in ("delivered", "cancelled"):
                if send.get("session") and (folder / state).exists():
                    found[str(number)] = {"state": state, "session": send["session"]}
        for entry, state in self._states(unattended):
            if entry["sketch"] == sketch_id and str(entry["send"]) not in found:
                found[str(entry["send"])] = {"state": state, "session": entry["session"]}
        return found

    def waiting_sends(self, unattended: set[str] = frozenset()) -> list[dict]:
        """Every send still in the line, of all sketches, oldest first."""
        return [{"sketch": entry["sketch"], "send": entry["send"], "title": str(entry.get("title", "")),
                 "session": entry["session"], "state": state}
                for entry, state in self._states(unattended)
                if (self.send_folder(entry) / "send.json").is_file()]

    def _drop_from_line(self, path: Path, entry: dict) -> None:
        with contextlib.suppress(FileNotFoundError):  # its Sent folder may be gone
            (self.send_folder(entry) / "cancelled").touch()
        _retry(lambda: path.unlink(missing_ok=True))

    def cancel(self, sketch_id: str, number: int) -> None:
        """Takes a send out of the line. What Claude already holds cannot be taken back."""
        if not self.line():
            return
        with self._only_one("line.lock"):
            for path, entry in self.line():
                if (entry["sketch"], entry["send"]) == (sketch_id, number):
                    self._drop_from_line(path, entry)

    def send_again(self, sketch_id: str, number: int) -> None:
        """The person's word that a send which waited too long is still wanted."""
        with self._only_one("line.lock"):
            for path, entry in self.line():
                if (entry["sketch"], entry["send"]) == (sketch_id, number) and entry["state"] == "waiting":
                    _write_json(path, {**entry, "queued": time.time_ns(), "tries": 0})

    def clear_line(self) -> None:
        if not self.line():
            return
        with self._only_one("line.lock"):
            for path, entry in self.line():
                self._drop_from_line(path, entry)

    def send(self, sketch_id: str, body: dict, start: dict | None = None) -> dict:
        """`start`, {"folder", "name", "seen"} and for one that starts by itself "auto" and "remote", is for a new Claude session, which only the window's bridge
        asks for: nothing in `body` can."""
        target, listener = body.get("target"), body.get("listener")
        choice, notes, pages = body.get("choice"), body.get("notes"), body.get("pages")
        if target not in ("new", "this"):
            raise StoreError("'target' must be 'new' or 'this'")
        if listener is not None:
            check_id(listener)
        session = body.get("session")
        if session is not None:
            check_id(session)
            if listener is not None or target != "this":
                raise StoreError("A send to a Claude session names no listener, and its target is 'this'")
        if start is not None and (session is not None or listener is not None):
            raise StoreError("A send to a new Claude session names no session and no listener")
        if choice is not None and not isinstance(choice, str):
            raise StoreError("'choice' must be text or null")
        if not isinstance(notes, str):
            raise StoreError("'notes' must be text")
        if not isinstance(pages, list):
            raise StoreError("'pages' must be a list")
        try:
            return self._send(sketch_id, target, listener, choice, notes, pages, session, start)
        except OSError as problem:
            raise StoreError(f"It could not be saved to be sent: {_why(problem)}", 507) from None

    def _send(self, sketch_id: str, target: str, listener: str | None, choice: str | None,
              notes: str, pages: list, session: str | None, start: dict | None) -> dict:
        with self.lock:
            path = self.find(sketch_id)
            sketch, stamp, pictures = read_file(path)
            sketch["title"] = path.stem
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
                closeups, without = check_closeups(page.get("closeups", []), page.get("no_closeup", []))
                # Nobody needs to look at an untouched copy of the original.
                kinds = ["drawn"] if marked or page.get("original") is None else []
                if page.get("original") is not None:
                    kinds.append("original")
                files = {}
                for kind in kinds:
                    source = check_image_name(page.get(kind))
                    data = pictures.get(source) or self.picture(sketch_id, source)
                    files[kind] = f"{stem}-{kind}{Path(source).suffix}"
                    copies.append((data, files[kind]))
                    if kind == "drawn" or "drawn" not in kinds:
                        width, height = image_size(data)  # of the page, if it was drawn
                listed.append({"id": page.get("id"), "name": page["name"], "note": note,
                               "marked": marked, "layers": layers, **files})
                if isinstance(page.get("id"), str) and answers.get(page["id"]):
                    listed[-1]["capture"] = answers[page["id"]]
                if pins:  # their places mean nothing without the size of the picture
                    listed[-1].update(pins=pins, size=f"{width}x{height}")
                for at, closeup in enumerate(closeups, 1):
                    source = check_image_name(closeup.get("image"))
                    name = f"{stem}-closeup-{at}{Path(source).suffix}"
                    copies.append((pictures.get(source) or self.picture(sketch_id, source), name))
                    listed[-1].setdefault("closeups", []).append(
                        {"file": name, "numbers": closeup["numbers"], "around": closeup["around"]})
                if without:
                    listed[-1]["no_closeup"] = without

            sent = self.root / SENT / sketch_id
            sent.mkdir(parents=True, exist_ok=True)
            number = max((int(p.name) for p in sent.iterdir() if p.name.isdecimal()), default=0) + 1
            folder = sent / str(number)
            folder.mkdir()
            for data, name in copies:
                _write(folder / name, data)
            brief = folder / "brief.md"
            asked_here = (self._record(sketch_id) or {}).get("request") == _request(sketch)
            _write(brief, _brief(sketch, target, choice, notes, listed, folder, asked_here)
                   .encode("utf-8", "replace"))
            answered_now = bool(sketch["ask"]) and not sketch["ask"]["answered"]
            if answered_now:
                sketch["ask"]["answered"] = True
                sketch.update(id=sketch_id, revision=sketch["revision"] + 1, updated=now())
                try:
                    if unwritable(path):
                        raise PermissionError(13, unwritable(path))
                    stamp = write_file(path, sketch, pictures)
                except (OSError, StoreError):  # the answer is sent all the same
                    answered_now = False
                    sketch["revision"] -= 1
            record = {"send": number, "target": target, "listener": listener, "choice": choice,
                      "notes": notes, "pages": listed, "sent": now()}
            if session:
                record.update(session=session, ref=f"ASC-{secrets.token_hex(8)}")
            if start:
                record["start"] = f"ASC-{secrets.token_hex(8)}"
            if session:  # first: a crash between the two then loses nothing
                self.queue(session, sketch_id, sketch["title"], record)
            if start:
                # First, so that no send exists of which the page says that it was not saved.
                self.add_start({"ref": record["start"], "sketch": sketch_id, "send": number,
                                "name": start["name"], "folder": start["folder"],
                                "seen": bool(start.get("seen")), "at": time.time(),
                                **({"auto": True, "remote": bool(start.get("remote"))} if start.get("auto") else {})})
                # It is for the new session: not one for another AI to find unread.
                self.mark_read(folder)
            _write_json(folder / "send.json", record)
        # A listener that was just killed still looks live, so only the read marker counts.
        # Waited for outside the lock.
        deadline = time.monotonic() + (READ_SECONDS if listener in live else 0)
        while not self.is_read(folder) and time.monotonic() < deadline:
            time.sleep(0.1)
        return {"send": number, "delivered": not start and self.is_read(folder), "queued": bool(session),
                "start": record.get("start"),
                "revision": sketch["revision"],
                "answered_now": answered_now, "stamp": stamp, "at": _place(path),
                "paste": self.paste_line(folder)}


def runs(entry: dict) -> bool:
    """Whether the process that a start was made with still runs."""
    born = entry.get("born")
    return born is not None and process_born(entry.get("pid")) == born


def _launch(entry: dict, known: bool) -> str:
    """How a session that starts by itself is doing, while its first prompt has not been seen.
    "launching", and "asking" after a while; "ended" before it started; where the program cannot
    know whether it started (`known`), "window" and "closed"."""
    if runs(entry):
        if not known:
            return "window"
        since = entry.get("launched")
        return "launching" if type(since) is float and _fresh(since, ASK_SECONDS) else "asking"
    if entry.get("failed") or "launched" not in entry:  # known not to have been started
        return "ended"
    if entry.get("born") is None:
        # Between saying that it starts and saying what was started, or stopped there.
        since = entry.get("launched")
        return "launching" if type(since) is float and _fresh(since, ASK_SECONDS) else "closed"
    return "ended" if known else "closed"


def process_born(pid: object) -> float | None:
    """When the running process with this ID was started, which tells it from a later one with the
    same ID. None if none runs."""
    if type(pid) is not int or not 0 < pid < 2**32:
        return None
    if os.name != "nt":
        try:
            os.kill(pid, 0)
        except OSError:
            return None
        return 0.0
    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.OpenProcess.restype = ctypes.c_void_p
    handle = kernel32.OpenProcess(0x1000 | 0x00100000, False, pid)  # QUERY_LIMITED, SYNCHRONIZE
    if not handle:
        return None
    try:
        times = (ctypes.c_uint64 * 4)()
        if (kernel32.WaitForSingleObject(ctypes.c_void_p(handle), 0) == 0
                or not kernel32.GetProcessTimes(ctypes.c_void_p(handle), *(ctypes.byref(times, n * 8)
                                                                           for n in range(4)))):
            return None
        return times[0] / 1e7 - 11644473600  # from 1601 to 1970
    finally:
        kernel32.CloseHandle(ctypes.c_void_p(handle))


def _find_in(path: str, ref: str, start: int) -> tuple[bool, bool, bool, int]:
    """(delivered, enqueued, at the wake limit, where to look from next time), from the transcript's
    rows at or after `start` that hold the reference. A `queue-operation` row is Claude keeping the
    message; a row of another type is Claude having it. The format is Claude's own, so a row that
    cannot be read, or has no type, proves nothing."""
    wanted = ref.encode("ascii", "replace")
    enqueued = limit = False
    at = start
    try:
        with open(path, "rb") as file:
            end = file.seek(0, os.SEEK_END)
            at = file.seek(start if 0 <= start <= end else 0)
            while row := file.readline(MOST_ROW):
                if not row.endswith(b"\n") and len(row) < MOST_ROW:
                    break  # still being written
                if wanted in row:
                    try:
                        found = json.loads(row.decode("utf-8"))
                    except (ValueError, RecursionError):
                        found = None
                    kind = found.get("type") if isinstance(found, dict) else None
                    if kind == "queue-operation":
                        enqueued, limit = True, limit or WAKE_LIMIT in row
                    elif isinstance(kind, str):
                        return True, enqueued, limit, at
                at = file.tell()
    except OSError:
        pass
    return False, enqueued, limit, at


def _without(brief: str, files: set[str]) -> str:
    """A brief whose lines naming these pictures say instead that they were removed."""
    lines, said, gone = [], False, False
    for line in brief.split("\n"):
        kind, found, path = line.partition(": ")
        if gone and line.startswith("  Shows: "):
            continue
        gone = False
        if found and kind == CLOSEUP_LINE and Path(path).name in files:
            lines.append(f"{CLOSEUP_LINE} removed by the person")
            gone = True
            continue
        if found and kind in ("Drawn", "Original") and Path(path).name in files:
            if not said:
                lines.append(REMOVED)
            said = True
            continue
        if line.startswith("## "):
            said = False
        lines.append(line)
    return "\n".join(lines)


def _one_line(value: str) -> str:
    return " ".join(value.split())


def _quoted(value: str) -> list[str]:
    """What the user wrote, so that no line of it can look like part of the brief."""
    return [f"> {line}" for line in value.splitlines()]


def _pin_line(pin: dict) -> str:
    """One number, on one line. Its text comes after the number, so it can start no line."""
    at = f"({pin['x']}, {pin['y']})"
    if "shape" in pin:
        left, top, right, bottom = pin["around"]
        where = f"{PIN_SHAPES[pin['shape']]} around ({left}, {top}) to ({right}, {bottom}), number at {at}"
    else:
        where = f"at {at}" if "x2" not in pin else f"points to ({pin['x2']}, {pin['y2']}), number at {at}"
    text = _one_line(pin_text(pin.get("text", "")))
    if not text:
        return f"- {pin['number']}: (no text) {where}"
    stop = "" if text[-1] in ".!?:;," else "."
    return f"- {pin['number']}: {text}{stop} {where[0].upper()}{where[1:]}"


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
           pages: list[dict], folder: Path, asked_here: bool) -> str:
    where = "start a new session" if target == "new" else "carry on in this session"
    lines = [f"# {_one_line(sketch['title'])}", "", f"Target: {target} ({where})"]
    if sketch["ask"]:
        lines += ["", "## Question", *([] if asked_here else ["This request came with the file"]),
                  *_quoted(_one_line(str(sketch["ask"]["question"])))]
    if choice is not None:
        lines += ["", f"Choice: {_one_line(choice)}"]
    labels, left = _labels(sketch["pages"], pages)
    for number, (page, label) in enumerate(zip(pages, labels), 1):
        lines += ["", f"## {number} of {len(pages)}: {label}"]
        if page.get("capture"):
            lines += ["Answers your capture request:" if asked_here else
                      "This request came with the file. It asked for this capture:",
                      *_quoted(page["capture"])]
        if page.get("pins"):
            lines += [f"Picture size: {page['size']}", "Numbers:"]
            for pin in page["pins"]:
                lines.append(_pin_line(pin))
                for closeup in page.get("closeups", []):
                    if pin["number"] in closeup["numbers"]:
                        x1, y1, x2, y2 = closeup["around"]
                        lines += [f"{CLOSEUP_LINE}: {folder / closeup['file']}",
                                  f"  Shows: ({x1}, {y1}) to ({x2}, {y2}) of the picture, at full size"]
            if page.get("no_closeup"):
                lines.append(f"No close-up for: {', '.join(map(str, page['no_closeup']))}")
        lines += ["Note:", *_quoted(page["note"])] if page["note"].strip() else ["No note"]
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
    return plain("\n".join(lines) + "\n")
