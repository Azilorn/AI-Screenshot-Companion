"""Pictures of windows and screens, for the window's Capture button (app.py). docs/design.md
describes it.

Windows only, with ctypes. Pictures and window titles stay in memory: this module writes nothing
and logs nothing. The process must be DPI aware per monitor (app.set_dpi_aware), so that all sizes
and places are real pixels.

A picture is (width, height, bytes), four bytes a pixel as blue, green, red and one not used,
rows from the top.
"""

import contextlib
import ctypes
import os
import struct
import threading
import time
import zlib
from ctypes import wintypes
from pathlib import Path

PREVIEW = (192, 120)  # the most a window's preview measures
MOST_WINDOWS = 100
NAME_CHARS = 60
SETTLE_SECONDS = 0.35  # for Windows to finish moving a window out of the way, or to the front
TIME_LIMIT = 10  # seconds for one capture, or for finding the windows
PREVIEW_SECONDS = 4  # for all the list's previews together
NOT_RESPONDING = "That window is not responding"
TOO_SLOW = "Windows did not answer in time, so nothing was added"
# Programs whose own name says little.
SHORT_NAMES = {"msedge": "Edge", "applicationframehost": "App"}
SHELL_CLASSES = {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"}
PROTECTED = ("That picture came out empty, so nothing was added. The window may show protected "
             "content, which Windows does not let other programs copy.")


class CaptureError(Exception):
    """Why there is no picture, in words for the person. Never holds a window's title."""


class _Header(ctypes.Structure):  # BITMAPINFOHEADER
    _fields_ = [("size", wintypes.DWORD), ("width", wintypes.LONG), ("height", wintypes.LONG),
                ("planes", wintypes.WORD), ("bits", wintypes.WORD), ("compression", wintypes.DWORD),
                ("image", wintypes.DWORD), ("x", wintypes.LONG), ("y", wintypes.LONG),
                ("used", wintypes.DWORD), ("important", wintypes.DWORD)]


class _Monitor(ctypes.Structure):  # MONITORINFO
    _fields_ = [("size", wintypes.DWORD), ("area", wintypes.RECT), ("work", wintypes.RECT),
                ("flags", wintypes.DWORD)]


_EachWindow = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
_EachMonitor = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HANDLE, wintypes.HDC,
                                  ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)


def _library(name: str, functions: dict):
    """Its own instance, so that the argument types set here change nothing for other code."""
    library = ctypes.WinDLL(name)
    for function, (result, *arguments) in functions.items():
        getattr(library, function).restype = result
        getattr(library, function).argtypes = arguments
    return library


if os.name == "nt":
    H, B, I, U, D = wintypes.HWND, wintypes.BOOL, ctypes.c_int, wintypes.UINT, wintypes.DWORD
    P, DC, OBJ = ctypes.c_void_p, wintypes.HDC, wintypes.HANDLE
    user32 = _library("user32", {
        "EnumWindows": (B, _EachWindow, wintypes.LPARAM), "IsWindow": (B, H), "IsWindowVisible": (B, H),
        "IsIconic": (B, H), "IsHungAppWindow": (B, H), "GetWindowTextW": (I, H, wintypes.LPWSTR, I),
        "GetClassNameW": (I, H, wintypes.LPWSTR, I), "GetWindowThreadProcessId": (D, H, P),
        "GetWindowLongW": (wintypes.LONG, H, I), "GetAncestor": (H, H, U), "GetShellWindow": (H,),
        "GetWindowRect": (B, H, P), "GetClientRect": (B, H, P), "ClientToScreen": (B, H, P),
        "GetWindowDisplayAffinity": (B, H, P), "GetDpiForWindow": (U, H),
        "MonitorFromWindow": (OBJ, H, D), "EnumDisplayMonitors": (B, DC, P, _EachMonitor, wintypes.LPARAM),
        "GetMonitorInfoW": (B, OBJ, P), "PrintWindow": (B, H, DC, U), "GetDC": (DC, H),
        "ReleaseDC": (I, H, DC), "SetWindowPos": (B, H, H, I, I, I, I, U), "SetForegroundWindow": (B, H),
        "SendMessageTimeoutW": (ctypes.c_ssize_t, H, U, wintypes.WPARAM, wintypes.LPARAM, U, U, P),
        "GetLayeredWindowAttributes": (B, H, P, P, P)})
    gdi32 = _library("gdi32", {
        "CreateCompatibleDC": (DC, DC), "DeleteDC": (B, DC), "DeleteObject": (B, OBJ),
        "SelectObject": (OBJ, DC, OBJ), "CreateDIBSection": (OBJ, DC, P, U, P, OBJ, D),
        "BitBlt": (B, DC, I, I, I, I, DC, I, I, D), "StretchBlt": (B, DC, I, I, I, I, DC, I, I, I, I, D),
        "SetStretchBltMode": (I, DC, I), "SetBrushOrgEx": (B, DC, I, I, P), "GdiFlush": (B,)})
    dwmapi = _library("dwmapi", {"DwmGetWindowAttribute": (ctypes.c_long, H, D, P, D),
                                 "DwmFlush": (ctypes.c_long,)})
    shcore = _library("shcore", {"GetDpiForMonitor": (ctypes.c_long, OBJ, I, P, P)})
    kernel32 = _library("kernel32", {
        "OpenProcess": (OBJ, D, B, D), "CloseHandle": (B, OBJ),
        "QueryFullProcessImageNameW": (B, OBJ, D, wintypes.LPWSTR, P)})


def _box(rect) -> tuple[int, int, int, int]:
    """x, y, width, height."""
    return rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top


def _overlap(a: tuple, b: tuple) -> tuple[int, int, int, int] | None:
    x, y = max(a[0], b[0]), max(a[1], b[1])
    width, height = min(a[0] + a[2], b[0] + b[2]) - x, min(a[1] + a[3], b[1] + b[3]) - y
    return (x, y, width, height) if width > 0 and height > 0 else None


# ---------------------------------------------------------------- what there is to capture

def _monitor_dpi(handle) -> int:
    across, down = wintypes.UINT(), wintypes.UINT()
    shcore.GetDpiForMonitor(handle, 0, ctypes.byref(across), ctypes.byref(down))
    return across.value or 96


def monitors() -> list[dict]:
    """The main one first, then from left to right. Places may be negative."""
    found = []

    def each(handle, dc, rect, data) -> bool:
        info = _Monitor()
        info.size = ctypes.sizeof(info)
        if user32.GetMonitorInfoW(handle, ctypes.byref(info)):
            x, y, width, height = _box(info.area)
            found.append({"x": x, "y": y, "width": width, "height": height,
                          "primary": bool(info.flags & 1), "dpi": _monitor_dpi(handle)})
        return True

    user32.EnumDisplayMonitors(None, None, _EachMonitor(each), 0)
    return sorted(found, key=lambda m: (not m["primary"], m["x"], m["y"]))


def all_screens() -> tuple[int, int, int, int]:
    """The box around every monitor, with black where none is."""
    found = monitors()
    left, top = min(m["x"] for m in found), min(m["y"] for m in found)
    return (left, top, max(m["x"] + m["width"] for m in found) - left,
            max(m["y"] + m["height"] for m in found) - top)


def _handles() -> list[int]:
    """Every top level window, the one in front first."""
    found: list[int] = []
    user32.EnumWindows(_EachWindow(lambda handle, data: found.append(handle) or True), 0)
    return found


def _pid(handle: int) -> int:
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(handle, ctypes.byref(pid))
    return pid.value


def _title(handle: int) -> str:
    text = ctypes.create_unicode_buffer(512)
    user32.GetWindowTextW(handle, text, len(text))
    return text.value


def _cloaked(handle: int) -> bool:
    """Shown as far as Windows says, but not on screen: another virtual desktop, a suspended app."""
    value = wintypes.DWORD()
    dwmapi.DwmGetWindowAttribute(handle, 14, ctypes.byref(value), ctypes.sizeof(value))
    return bool(value.value)


def _frame(handle: int) -> tuple[int, int, int, int]:
    """The window as seen, without the unseen border Windows counts for resizing."""
    rect = wintypes.RECT()
    if dwmapi.DwmGetWindowAttribute(handle, 9, ctypes.byref(rect), ctypes.sizeof(rect)):
        user32.GetWindowRect(handle, ctypes.byref(rect))
    return _box(rect)


def _listable(handle: int, own: int) -> bool:
    if not user32.IsWindowVisible(handle) or user32.IsIconic(handle) or not _title(handle).strip():
        return False
    if _pid(handle) == own or _pid(user32.GetAncestor(handle, 3)) == own:  # it, or its owner
        return False
    style = user32.GetWindowLongW(handle, -20)
    if style & 0x80 and not style & 0x40000:  # a tool window that has no taskbar button
        return False
    name = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(handle, name, len(name))
    if name.value in SHELL_CLASSES or handle == user32.GetShellWindow() or _cloaked(handle):
        return False
    _, _, width, height = _frame(handle)
    return width > 0 and height > 0


def _program(handle: int) -> str:
    process = kernel32.OpenProcess(0x1000, False, _pid(handle))  # QUERY_LIMITED_INFORMATION
    if not process:
        return ""
    try:
        path = ctypes.create_unicode_buffer(32768)
        size = wintypes.DWORD(len(path))
        found = kernel32.QueryFullProcessImageNameW(process, 0, path, ctypes.byref(size))
        return Path(path.value).stem if found else ""
    finally:
        kernel32.CloseHandle(process)


def program_name(program: str) -> str:
    """What a captured window's page is called, before its number."""
    return page_name(SHORT_NAMES.get(program.lower()) or program[:1].upper() + program[1:], "Window")


def page_name(title: str, fallback: str) -> str:
    """Another program's text as a name: one line, nothing unseen, not too long."""
    text = " ".join("".join(c if c.isprintable() else " " for c in title).split())
    return text[:NAME_CHARS].strip() or fallback


def windows(own: int | None = None) -> list[dict]:
    """The windows that can be picked, the one in front first. Never one of this process, or of
    `own`."""
    own = own or os.getpid()
    found = [handle for handle in _handles() if _listable(handle, own)][:MOST_WINDOWS]
    return [{"id": handle, "title": page_name(_title(handle), "Window"), "program": _program(handle)}
            for handle in found]


# ---------------------------------------------------------------- never waiting for ever

def within(seconds: float, action, late: str):
    """What `action` gives, on a thread of its own. CaptureError(`late`) if it takes longer: a
    program that stopped answering can hold the thread for good, and it is then left behind."""
    found: list = []

    def work() -> None:
        try:
            found.append((action(), None))
        except BaseException as problem:
            found.append((None, problem))

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    thread.join(seconds)
    if not found:
        raise CaptureError(late)
    value, problem = found[0]
    if problem:
        raise problem
    return value


def responding(handle: int) -> bool:
    """Whether the window's program still takes messages. An empty one is sent, for a second at most."""
    if user32.IsHungAppWindow(handle):
        return False
    result = ctypes.c_size_t()
    return bool(user32.SendMessageTimeoutW(handle, 0, 0, 0, 0x2, 1000, ctypes.byref(result)))


def previews(handles: list[int], seconds: float = PREVIEW_SECONDS) -> dict[int, bytes]:
    """PNG previews by window, all drawn side by side. A slow window has none."""
    found: dict[int, bytes] = {}

    def one(handle: int) -> None:
        try:
            if small := preview(handle):
                found[handle] = png(small)
        except Exception:
            pass  # no preview; nothing of another window is logged

    threads = [threading.Thread(target=one, args=(handle,), daemon=True) for handle in handles]
    for thread in threads:
        thread.start()
    deadline = time.monotonic() + seconds
    for thread in threads:
        thread.join(max(0, deadline - time.monotonic()))
    return dict(found)


# ---------------------------------------------------------------- pixels

@contextlib.contextmanager
def _surface(width: int, height: int):
    """A drawing surface in memory: its context, a function that reads its pixels, and where they are."""
    dc = gdi32.CreateCompatibleDC(None)
    header = _Header(ctypes.sizeof(_Header), width, -height, 1, 32)
    bits = ctypes.c_void_p()
    bitmap = gdi32.CreateDIBSection(dc, ctypes.byref(header), 0, ctypes.byref(bits), None, 0)
    if not dc or not bitmap:
        gdi32.DeleteDC(dc)
        raise CaptureError("There is not enough memory for that picture")
    old = gdi32.SelectObject(dc, bitmap)

    def read() -> bytes:
        gdi32.GdiFlush()
        return ctypes.string_at(bits, width * height * 4)

    try:
        yield dc, read, bits
    finally:
        gdi32.SelectObject(dc, old)
        gdi32.DeleteObject(bitmap)
        gdi32.DeleteDC(dc)


def screen(x: int, y: int, width: int, height: int) -> tuple[int, int, bytes]:
    """What is on screen there now."""
    with _surface(width, height) as (dc, read, _):
        shown = user32.GetDC(None)
        try:
            # SRCCOPY with CAPTUREBLT, which includes see-through windows such as menus.
            if not gdi32.BitBlt(dc, 0, 0, width, height, shown, x, y, 0x40CC0020):
                raise CaptureError("Windows did not let the screen be copied")
        finally:
            user32.ReleaseDC(None, shown)
        return width, height, read()


def crop(shot: tuple[int, int, bytes], box: tuple[int, int, int, int]) -> tuple[int, int, bytes]:
    width, _, data = shot
    x, y, w, h = box
    return w, h, b"".join(data[(row * width + x) * 4:(row * width + x + w) * 4]
                          for row in range(y, y + h))


def blank(shot: tuple[int, int, bytes], box: tuple[int, int, int, int] | None = None) -> bool:
    """Whether every pixel there is black, which is what a picture that was not given looks like."""
    width, height, data = shot
    x, y, w, h = box or (0, 0, width, height)
    for row in range(y, y + h):
        line = data[(row * width + x) * 4:(row * width + x + w) * 4]
        if any(line[channel::4].count(0) != w for channel in range(3)):
            return False
    return True


def png(shot: tuple[int, int, bytes]) -> bytes:
    width, height, data = shot
    colors = bytearray(width * height * 3)
    colors[0::3], colors[1::3], colors[2::3] = data[2::4], data[1::4], data[0::4]
    rows, step = memoryview(colors), width * 3
    packed = zlib.compress(b"".join(b"\0" + bytes(rows[at:at + step])
                                    for at in range(0, len(colors), step)), 6)

    def chunk(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", packed) + chunk(b"IEND", b"")


# ---------------------------------------------------------------- one window

def _protected(handle: int) -> bool:
    """The window asked Windows to keep it out of pictures. A copy of the screen there would show
    black, or whatever is behind it."""
    affinity = wintypes.DWORD()
    return bool(user32.GetWindowDisplayAffinity(handle, ctypes.byref(affinity)) and affinity.value)


def _drawn(handle: int) -> tuple[int, int, bytes] | None:
    """The window drawing itself, even where it is covered. None if it gives nothing."""
    if user32.IsHungAppWindow(handle):
        return None
    rect = wintypes.RECT()
    user32.GetWindowRect(handle, ctypes.byref(rect))
    x, y, width, height = _box(rect)
    seen = _overlap(_frame(handle), (x, y, width, height))
    if width < 1 or height < 1 or not seen:
        return None
    with _surface(width, height) as (dc, read, _):
        if not user32.PrintWindow(handle, dc, 2):  # PW_RENDERFULLCONTENT
            return None
        shot = read()
    return crop((width, height, shot), (seen[0] - x, seen[1] - y, seen[2], seen[3]))


def _inside(handle: int, frame: tuple) -> tuple[int, int, int, int] | None:
    """The window's contents within the picture of its frame, without the title bar."""
    rect, corner = wintypes.RECT(), wintypes.POINT()
    user32.GetClientRect(handle, ctypes.byref(rect))
    user32.ClientToScreen(handle, ctypes.byref(corner))
    seen = _overlap((corner.x, corner.y, rect.right, rect.bottom), frame)
    return seen and (seen[0] - frame[0], seen[1] - frame[1], seen[2], seen[3])


def _empty(handle: int, shot: tuple[int, int, bytes]) -> bool:
    """Whether the window's contents came out black. Its edges are not looked at: a border or a
    rounded corner there may show something even when the contents do not."""
    box = _inside(handle, _frame(handle)) or (0, 0, shot[0], shot[1])
    edge = round(12 * user32.GetDpiForWindow(handle) / 96)
    x, y, width, height = box
    if width > 4 * edge and height > 4 * edge:
        box = x + edge, y + edge, width - 2 * edge, height - 2 * edge
    return blank(shot, box)


def _unseen(handle: int) -> bool:
    """Whether a layered window is fully transparent. One that does not say is taken to be seen."""
    alpha, flags = wintypes.BYTE(), wintypes.DWORD()
    return bool(user32.GetLayeredWindowAttributes(handle, None, ctypes.byref(alpha), ctypes.byref(flags))
                and flags.value & 0x2 and not alpha.value)


def _covered(handle: int, area: tuple) -> bool:
    """Whether another program's window is over this one, and so would be in a copy of the screen."""
    pid = _pid(handle)
    for above in _handles():
        if above == handle:
            return False
        if not user32.IsWindowVisible(above) or user32.IsIconic(above) or _cloaked(above):
            continue
        style = user32.GetWindowLongW(above, -20)
        # See-through to the mouse and to the eye: it would not be in the picture.
        if style & 0x80000 and style & 0x20 and _unseen(above):
            continue
        if _pid(above) != pid and _overlap(_frame(above), area):
            return True
    return True  # it is not among the windows any more


def _from_front(handle: int) -> tuple[int, int, bytes]:
    """Brings the window to the front and copies the screen where it is."""
    on_top = user32.GetWindowLongW(handle, -20) & 0x8
    keep = 0x1 | 0x2 | 0x40 | 0x4000  # size, place; show; without waiting for its program
    user32.SetWindowPos(handle, -1, 0, 0, 0, 0, keep)
    try:
        user32.SetForegroundWindow(handle)
        # Asked again: Windows may ignore the first until the other program has taken its turn.
        time.sleep(SETTLE_SECONDS)
        user32.SetWindowPos(handle, -1, 0, 0, 0, 0, keep)
        time.sleep(SETTLE_SECONDS)
        dwmapi.DwmFlush()
        area = _overlap(_frame(handle), all_screens())
        if not area or _covered(handle, area):
            raise CaptureError("That window could not be brought to the front, so nothing was added. "
                               "Bring it to the front yourself and capture the screen or an area.")
        return screen(*area)
    finally:
        if not on_top:
            user32.SetWindowPos(handle, -2, 0, 0, 0, 0, 0x1 | 0x2 | 0x10 | 0x4000)


def window(handle: int) -> tuple[int, int, bytes]:
    """A picture of one window from windows()."""
    if not user32.IsWindow(handle) or not user32.IsWindowVisible(handle):
        raise CaptureError("That window has closed")
    if user32.IsIconic(handle):
        raise CaptureError("That window is minimised. Restore it and try again.")
    if not responding(handle):
        raise CaptureError(NOT_RESPONDING)
    if _protected(handle):
        raise CaptureError(PROTECTED)
    shot = None
    # A window drawn for another scaling than its monitor's would draw itself at the wrong size.
    if user32.GetDpiForWindow(handle) == _monitor_dpi(user32.MonitorFromWindow(handle, 2)):
        shot = _drawn(handle)
    if shot is None or _empty(handle, shot):
        shot = _from_front(handle)
        if _empty(handle, shot):
            raise CaptureError(PROTECTED)
    return shot


def preview(handle: int) -> tuple[int, int, bytes] | None:
    """A small picture for the list, without moving anything. None if the window gives none."""
    if _protected(handle) or not responding(handle):
        return None
    shot = _drawn(handle)
    if shot is None or blank(shot):
        return None
    width, height, data = shot
    # Drawn for another scaling, it fills only the top left of the picture.
    share = user32.GetDpiForWindow(handle) / _monitor_dpi(user32.MonitorFromWindow(handle, 2))
    used = max(1, min(width, round(width * share))), max(1, min(height, round(height * share)))
    scale = min(1, PREVIEW[0] / used[0], PREVIEW[1] / used[1])
    small = max(1, round(used[0] * scale)), max(1, round(used[1] * scale))
    with _surface(width, height) as (source, _, bits), _surface(*small) as (target, read, _):
        ctypes.memmove(bits, data, len(data))
        gdi32.SetStretchBltMode(target, 4)  # HALFTONE
        gdi32.SetBrushOrgEx(target, 0, 0, None)
        gdi32.StretchBlt(target, 0, 0, *small, source, 0, 0, *used, 0x00CC0020)
        return (*small, read())
