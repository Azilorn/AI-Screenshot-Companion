"""The program's place outside its window: the shortcut that captures from anywhere, the window it
freezes the screen in, the icon by the clock, and "Start with Windows". docs/design.md describes it.

Windows only, with ctypes. One thread (Desk) owns the hotkey, the icon and the capture window.
Nothing here can be reached by a route or a command: only the person's keys and clicks.
Every call that changes something on the person's computer is a function of its own near the top,
which the tests replace.
"""

import ctypes
import os
import queue
import threading
import time
import traceback
from ctypes import wintypes

import capture

DEFAULT_SHORTCUT = "Ctrl+Shift+PrintScreen"
MODIFIERS = {"Alt": 0x1, "Ctrl": 0x2, "Shift": 0x4}
# F12 belongs to Windows' debugger.
KEYS = {"PrintScreen": 0x2C, **{f"F{n}": 0x6F + n for n in range(1, 12)},
        **{c: ord(c) for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"}}
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
NO_REPEAT = 0x4000
HOTKEY_ID = 1
MENU = ((1, "Open"), (2, "Capture"), (3, "Options"), (0, ""), (4, "Quit"))
HINT = "Drag an area, click a window, or press Enter for the whole screen.  Esc cancels."
DRAG_PIXELS = 5  # less than this is a click
MOST_SECONDS = 120  # the capture window never stays longer
SETTLE_SECONDS = 0.35


def parse(shortcut: str) -> tuple[int, int]:
    """(modifiers, key) of "Ctrl+Shift+PrintScreen", or ValueError."""
    *names, key = str(shortcut).split("+")
    if key not in KEYS or len(set(names)) != len(names) or any(name not in MODIFIERS for name in names):
        raise ValueError("That is not a shortcut this program can use")
    # With one only it would be typing, or a shortcut of every program.
    if len(key) == 1 and len(names) < 2:
        raise ValueError("A letter or a digit needs two of Ctrl, Shift and Alt with it")
    if key != "PrintScreen" and not names:
        raise ValueError("That key needs Ctrl, Shift or Alt with it")
    return sum(MODIFIERS[name] for name in names), KEYS[key]


def spoken(shortcut: str) -> str:
    return shortcut.replace("PrintScreen", "Print Screen")


# ---------------------------------------------------------------- where a press lands
# No window is needed for these, so they are tested without one. Places are pixels of the frozen
# monitor, from its top left.

def window_at(point: tuple[int, int], windows: list[tuple]) -> tuple | None:
    """The first of (box, handle, program), which come front first, under the point."""
    x, y = point
    for box, handle, program in windows:
        left, top, width, height = box
        if left <= x < left + width and top <= y < top + height:
            return box, handle, program
    return None


def dragged(start: tuple[int, int], end: tuple[int, int], size: tuple[int, int]) -> tuple | None:
    """The box between two points, within the monitor."""
    left, right = sorted(max(0, min(size[0], x)) for x in (start[0], end[0]))
    top, bottom = sorted(max(0, min(size[1], y)) for y in (start[1], end[1]))
    return (left, top, right - left, bottom - top) if right > left and bottom > top else None


class Selection:
    """What the mouse and keys pick. Each method answers None to go on, ("cancel",) or
    (kind, box, handle, program) with kind "area", "window" or "screen"."""

    def __init__(self, size: tuple[int, int], windows: list[tuple]) -> None:
        self.size, self.windows = size, windows
        self.start = self.end = None  # of the button held down
        self.hover = (-1, -1)

    def shown(self) -> tuple | None:
        """The box to light up."""
        if self.start and self.dragging():
            return dragged(self.start, self.end, self.size)
        found = window_at(self.hover, self.windows)
        return dragged(found[0][:2], (found[0][0] + found[0][2], found[0][1] + found[0][3]),
                       self.size) if found else None

    def dragging(self) -> bool:
        return max(abs(self.end[0] - self.start[0]), abs(self.end[1] - self.start[1])) >= DRAG_PIXELS

    def press(self, point):
        self.start = self.end = self.hover = point

    def move(self, point):
        self.hover = point
        if self.start:
            self.end = point

    def release(self, point):
        if not self.start:
            return None  # the button went down before the capture window was there
        self.move(point)
        if self.dragging():
            box = dragged(self.start, self.end, self.size)
            self.start = None
            return ("area", box, None, "") if box else None
        self.start = None
        found = window_at(point, self.windows)
        if not found:
            return None
        box = dragged(found[0][:2], (found[0][0] + found[0][2], found[0][1] + found[0][3]), self.size)
        return ("window", box, found[1], found[2]) if box else None

    def enter(self):
        return ("screen", (0, 0, *self.size), None, "")

    def cancel(self):
        return ("cancel",)


# ---------------------------------------------------------------- Windows

LRESULT = ctypes.c_ssize_t
WindowProc = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)


class _Class(ctypes.Structure):  # WNDCLASSW
    _fields_ = [("style", wintypes.UINT), ("proc", WindowProc), ("class_extra", ctypes.c_int),
                ("window_extra", ctypes.c_int), ("instance", wintypes.HANDLE), ("icon", wintypes.HANDLE),
                ("cursor", wintypes.HANDLE), ("background", wintypes.HANDLE), ("menu", wintypes.LPCWSTR),
                ("name", wintypes.LPCWSTR)]


class _Paint(ctypes.Structure):  # PAINTSTRUCT
    _fields_ = [("dc", wintypes.HDC), ("erase", wintypes.BOOL), ("area", wintypes.RECT),
                ("restore", wintypes.BOOL), ("update", wintypes.BOOL), ("reserved", ctypes.c_byte * 32)]


class _Notify(ctypes.Structure):  # NOTIFYICONDATAW
    _fields_ = [("size", wintypes.DWORD), ("window", wintypes.HWND), ("id", wintypes.UINT),
                ("flags", wintypes.UINT), ("message", wintypes.UINT), ("icon", wintypes.HANDLE),
                ("tip", wintypes.WCHAR * 128), ("state", wintypes.DWORD), ("state_mask", wintypes.DWORD),
                ("info", wintypes.WCHAR * 256), ("version", wintypes.UINT),
                ("info_title", wintypes.WCHAR * 64), ("info_flags", wintypes.DWORD),
                ("guid", ctypes.c_byte * 16), ("balloon_icon", wintypes.HANDLE)]


if os.name == "nt":
    H, B, I, U, D, P = (wintypes.HWND, wintypes.BOOL, ctypes.c_int, wintypes.UINT, wintypes.DWORD,
                        ctypes.c_void_p)
    DC, OBJ, W, L = wintypes.HDC, wintypes.HANDLE, wintypes.WPARAM, wintypes.LPARAM
    user32 = capture._library("user32", {
        "RegisterClassW": (wintypes.ATOM, P), "UnregisterClassW": (B, wintypes.LPCWSTR, OBJ),
        "CreateWindowExW": (H, D, wintypes.LPCWSTR, wintypes.LPCWSTR, D, I, I, I, I, H, OBJ, OBJ, P),
        "DestroyWindow": (B, H), "DefWindowProcW": (LRESULT, H, U, W, L), "ShowWindow": (B, H, I),
        "ShowWindowAsync": (B, H, I), "IsWindowVisible": (B, H), "IsIconic": (B, H),
        "SetForegroundWindow": (B, H), "GetForegroundWindow": (H,), "SetFocus": (H, H),
        "GetMessageW": (B, P, H, U, U), "TranslateMessage": (B, P), "DispatchMessageW": (LRESULT, P),
        "PostMessageW": (B, H, U, W, L), "PostQuitMessage": (None, I), "SetTimer": (W, H, W, U, P),
        "KillTimer": (B, H, W), "SetCapture": (H, H), "ReleaseCapture": (B,),
        "InvalidateRect": (B, H, P, B), "UpdateWindow": (B, H), "BeginPaint": (DC, H, P),
        "EndPaint": (B, H, P), "LoadCursorW": (OBJ, OBJ, P), "GetCursorPos": (B, P),
        "DrawTextW": (I, DC, wintypes.LPCWSTR, I, P, U), "FillRect": (I, DC, P, OBJ),
        "FrameRect": (I, DC, P, OBJ), "RegisterHotKey": (B, H, I, U, U), "UnregisterHotKey": (B, H, I),
        "RegisterWindowMessageW": (U, wintypes.LPCWSTR), "LoadImageW": (OBJ, OBJ, wintypes.LPCWSTR, U, I, I, U),
        "DestroyIcon": (B, OBJ), "GetSystemMetrics": (I, I), "CreatePopupMenu": (OBJ,),
        "AppendMenuW": (B, OBJ, U, W, wintypes.LPCWSTR), "DestroyMenu": (B, OBJ),
        "TrackPopupMenu": (I, OBJ, U, I, I, I, H, P), "SetMenuDefaultItem": (B, OBJ, U, U)})
    gdi32 = capture._library("gdi32", {
        "BitBlt": (B, DC, I, I, I, I, DC, I, I, D), "CreateSolidBrush": (OBJ, D), "DeleteObject": (B, OBJ),
        "SelectObject": (OBJ, DC, OBJ), "SetBkMode": (I, DC, I), "SetTextColor": (D, DC, D),
        "CreateFontW": (OBJ, I, I, I, I, I, D, D, D, D, D, D, D, D, wintypes.LPCWSTR)})
    shell32 = capture._library("shell32", {"Shell_NotifyIconW": (B, D, P)})
    kernel32 = capture._library("kernel32", {"GetModuleHandleW": (OBJ, wintypes.LPCWSTR)})


# ---------------------------------------------------------------- what changes the computer

def register_hotkey(window: int, modifiers: int, key: int) -> bool:
    """False if another program has it."""
    return bool(user32.RegisterHotKey(window, HOTKEY_ID, modifiers | NO_REPEAT, key))


def unregister_hotkey(window: int) -> None:
    user32.UnregisterHotKey(window, HOTKEY_ID)


def shell_notify(action: int, data) -> bool:
    """The icon by the clock: 0 adds, 1 changes, 2 removes."""
    return bool(shell32.Shell_NotifyIconW(action, ctypes.byref(data)))


def open_run_key(path: str, write: bool):
    """The registry key of programs that start with Windows, of this user."""
    import winreg

    if write:
        return winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_SET_VALUE)
    return winreg.OpenKey(winreg.HKEY_CURRENT_USER, path)


def show_overlay(overlay: "Overlay") -> None:
    """Covers a monitor with its frozen picture and takes the keyboard."""
    window = overlay.window
    user32.ShowWindow(window, 5)
    user32.SetForegroundWindow(window)
    user32.SetFocus(window)


def own_windows(area: tuple) -> list[int]:
    """This program's windows that show on the monitor."""
    return [handle for handle in capture._handles()
            if capture._pid(handle) == os.getpid() and user32.IsWindowVisible(handle)
            and not user32.IsIconic(handle) and capture._overlap(capture._frame(handle), area)]


def show_window(handle: int, how: int) -> None:
    """0 hides; 8 shows where it was, without taking the keyboard."""
    user32.ShowWindowAsync(handle, how)


def startup(name: str) -> bool:
    import winreg

    try:
        with open_run_key(RUN_KEY, False) as key:
            winreg.QueryValueEx(key, name)
        return True
    except OSError:
        return False


def set_startup(name: str, command: str | None) -> None:
    """Writes the entry, or removes it for None. OSError if Windows refuses."""
    import winreg

    if command is None and not startup(name):
        return
    with open_run_key(RUN_KEY, True) as key:
        if command is None:
            winreg.DeleteValue(key, name)
        else:
            winreg.SetValueEx(key, name, 0, winreg.REG_SZ, command)


# ---------------------------------------------------------------- the capture window

class Overlay:
    """A frozen, dimmed picture of one monitor in a window exactly over it. Whatever goes wrong, or
    takes the keyboard from it, ends it. `done` gets the Selection's answer, once."""

    CLASS = "AI-Screenshot-Companion capture"
    kept = None  # the last one: its window procedure must not be freed while Windows is still in it

    def __init__(self, area: tuple, shot: tuple, windows: list, dpi: int, done) -> None:
        Overlay.kept = self
        x, y, width, height = area
        self.size = width, height
        self.selection = Selection(self.size, windows)
        self.done, self.window, self.surfaces, self.brushes, self.font = done, None, [], [], None
        self.born = time.monotonic()
        try:
            dim = shot[2].translate(bytes(value * 45 // 100 for value in range(256)))
            for data in (shot[2], dim, None):  # bright, dim, and where a frame is put together
                surface = capture._surface(width, height)
                dc, _, bits = surface.__enter__()
                self.surfaces.append((surface, dc))
                if data:
                    ctypes.memmove(bits, data, len(data))
            self.brushes = [gdi32.CreateSolidBrush(color) for color in (0xFFFFFF, 0x221D1C)]
            self.font = gdi32.CreateFontW(-round(14 * dpi / 96), 0, 0, 0, 400, 0, 0, 0, 1, 0, 0, 5, 0, "Segoe UI")
            self.padding = round(9 * dpi / 96)
            self.proc = WindowProc(self.handle)
            instance = kernel32.GetModuleHandleW(None)
            kind = _Class(0, self.proc, 0, 0, instance, None, user32.LoadCursorW(None, 32515), None,
                          None, self.CLASS)
            user32.UnregisterClassW(self.CLASS, instance)
            if not user32.RegisterClassW(ctypes.byref(kind)):
                raise OSError("The capture window could not be made")
            # Topmost, and no button in the taskbar.
            self.window = user32.CreateWindowExW(0x8 | 0x80, self.CLASS, "Capture", 0x80000000,
                                                 x, y, width, height, None, None, instance, None)
            if not self.window:
                raise OSError("The capture window could not be made")
            user32.SetTimer(self.window, 1, 300, None)
            show_overlay(self)
        except BaseException:
            self.close()
            raise

    def finish(self, answer: tuple) -> None:
        done, self.done = self.done, None
        self.close()
        if done:
            done(answer)

    def close(self) -> None:
        window, self.window = self.window, None
        if window:
            user32.ReleaseCapture()
            user32.DestroyWindow(window)
        surfaces, self.surfaces = self.surfaces, []
        for surface, _ in surfaces:
            surface.__exit__(None, None, None)
        brushes, self.brushes = self.brushes, []
        for each in [*brushes, self.font]:
            if each:
                gdi32.DeleteObject(each)
        self.font = None

    def paint(self) -> None:
        paint = _Paint()
        screen = user32.BeginPaint(self.window, ctypes.byref(paint))
        try:
            (_, bright), (_, dim), (_, back) = self.surfaces
            width, height = self.size
            gdi32.BitBlt(back, 0, 0, width, height, dim, 0, 0, 0xCC0020)
            box = self.selection.shown()
            if box:
                left, top, w, h = box
                gdi32.BitBlt(back, left, top, w, h, bright, left, top, 0xCC0020)
                user32.FrameRect(back, ctypes.byref(wintypes.RECT(left, top, left + w, top + h)), self.brushes[0])
            old = gdi32.SelectObject(back, self.font)
            text = wintypes.RECT(0, 0, width, height)
            user32.DrawTextW(back, HINT, -1, ctypes.byref(text), 0x400)  # measure
            wide, tall = text.right + 2 * self.padding, text.bottom + 2 * self.padding
            left = max(0, (width - wide) // 2)
            panel = wintypes.RECT(left, 2 * self.padding, left + wide, 2 * self.padding + tall)
            user32.FillRect(back, ctypes.byref(panel), self.brushes[1])
            gdi32.SetBkMode(back, 1)
            gdi32.SetTextColor(back, 0xFFFFFF)
            user32.DrawTextW(back, HINT, -1, ctypes.byref(panel), 0x25)  # one line, in the middle
            gdi32.SelectObject(back, old)
            gdi32.BitBlt(screen, 0, 0, width, height, back, 0, 0, 0xCC0020)
        finally:
            user32.EndPaint(self.window, ctypes.byref(paint))

    def lost(self) -> None:
        """Something else has the screen now: end, and give nothing the keyboard."""
        self.finish(("lost",))

    def handle(self, window, message, wparam, lparam) -> int:
        try:
            if not self.window or window != self.window:
                return user32.DefWindowProcW(window, message, wparam, lparam)
            point = ctypes.c_short(lparam & 0xFFFF).value, ctypes.c_short((lparam >> 16) & 0xFFFF).value
            answer = None
            if message == 0x000F:  # paint
                self.paint()
                return 0
            if message == 0x0014:  # erase background
                return 1
            if message == 0x0201:  # left button down
                user32.SetCapture(window)
                self.selection.press(point)
            elif message == 0x0200:  # mouse move
                self.selection.move(point)
            elif message == 0x0202:  # left button up
                user32.ReleaseCapture()
                answer = self.selection.release(point)
            elif message in (0x0205, 0x0010):  # right button up, close
                answer = self.selection.cancel()
            elif message == 0x0100 and wparam == 0x1B:  # Esc
                answer = self.selection.cancel()
            elif message == 0x0100 and wparam == 0x0D:  # Enter
                answer = self.selection.enter()
            elif message == 0x0006 and not wparam & 0xFFFF:  # no longer active
                answer = ("lost",)
            elif message == 0x007E:  # a monitor came, went or changed
                answer = ("lost",)
            elif message == 0x0113:  # each moment
                if user32.GetForegroundWindow() != window or time.monotonic() - self.born > MOST_SECONDS:
                    answer = ("lost",)
                else:
                    return 0
            else:
                return user32.DefWindowProcW(window, message, wparam, lparam)
            if answer:
                self.finish(answer)
            else:
                user32.InvalidateRect(window, None, False)
            return 0
        except BaseException:
            traceback.print_exc()
            self.lost()
            return 0


def monitor_under_mouse() -> tuple[int, dict]:
    """(number, monitor) with the mouse on it, else the main one."""
    point = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(point))
    found = capture.monitors()
    for number, m in enumerate(found):
        if m["x"] <= point.x < m["x"] + m["width"] and m["y"] <= point.y < m["y"] + m["height"]:
            return number, m
    return 0, found[0]


def windows_on(area: tuple) -> list[tuple]:
    """(box, handle, program) of the windows that can be picked there, front first, never this
    program's own."""
    found = []
    for each in capture.windows():
        seen = capture._overlap(capture._frame(each["id"]), area)
        if seen:
            found.append(((seen[0] - area[0], seen[1] - area[1], seen[2], seen[3]), each["id"], each["program"]))
    return found


# ---------------------------------------------------------------- the thread that holds it all

class Desk:
    """The hotkey, the icon by the clock and the capture window. Other threads reach it by call().

    `app` answers: begin_capture() -> bool, capture_ended(), captured(picture), capture_failed(why),
    open_window(), open_options(), quit()."""

    ICON_TRIES = 15  # two seconds apart, for a taskbar that is still starting

    CLASS = "AI-Screenshot-Companion desk"
    CALL, ICON_MESSAGE = 0x8000 + 1, 0x8000 + 2

    def __init__(self, app, title: str, icon_file: str) -> None:
        self.app, self.title, self.icon_file = app, title, icon_file
        self.kind = f"{self.CLASS} {id(self)}"
        self.calls: queue.Queue = queue.Queue()
        self.window = None
        self.overlay = None
        self.icon = None
        self.icon_wanted = False
        self.added = False  # whether Windows really shows the icon
        self.tries = 0
        self.taker = None  # the thread that is cutting out what was picked
        self.shortcut = None  # the one registered
        self.ready = threading.Event()
        self.thread = threading.Thread(target=self.run, daemon=True)

    def start(self) -> None:
        self.thread.start()
        self.ready.wait(10)

    def run(self) -> None:
        try:
            self.proc = WindowProc(self.handle)
            instance = kernel32.GetModuleHandleW(None)
            kind = _Class(0, self.proc, 0, 0, instance, None, None, None, None, self.kind)
            user32.UnregisterClassW(self.kind, instance)  # its procedure may be another's
            user32.RegisterClassW(ctypes.byref(kind))
            self.again = user32.RegisterWindowMessageW("TaskbarCreated")  # Explorer started anew
            # A window never shown, and not a message-only one, which would not hear of that.
            self.window = user32.CreateWindowExW(0x80, self.kind, self.title, 0x80000000, 0, 0, 0, 0,
                                                 None, None, instance, None)
        finally:
            self.ready.set()
        message = wintypes.MSG()
        while self.window and user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(message))
            user32.DispatchMessageW(ctypes.byref(message))
        user32.UnregisterClassW(self.kind, kernel32.GetModuleHandleW(None))

    def call(self, action, seconds: float = 10):
        """What `action` gives on the desk's thread."""
        if threading.current_thread() is self.thread:
            return action()
        found: list = []
        done = threading.Event()
        self.calls.put((action, found, done))
        if not self.window or not user32.PostMessageW(self.window, self.CALL, 0, 0) or not done.wait(seconds):
            raise OSError("The part of the program by the clock did not answer")
        value, problem = found[0]
        if problem:
            raise problem
        return value

    def stop(self) -> None:
        def end() -> None:
            if self.overlay:
                self.overlay.lost()
            self.unset_shortcut()
            self.icon_wanted = False
            self.drop_icon()
            window, self.window = self.window, None
            user32.DestroyWindow(window)
            user32.PostQuitMessage(0)

        if self.window:
            try:
                self.call(end)
            except OSError:
                traceback.print_exc()
            self.thread.join(5)

    # ---- the shortcut

    def set_shortcut(self, shortcut: str | None) -> bool:
        """Registers it instead of the one now, or none. False, keeping the one now, if another
        program has it."""
        def change() -> bool:
            if shortcut == self.shortcut:
                return True
            old = self.shortcut
            self.unset_shortcut()
            if shortcut is None:
                return True
            if register_hotkey(self.window, *parse(shortcut)):
                self.shortcut = shortcut
                return True
            if old and register_hotkey(self.window, *parse(old)):
                self.shortcut = old
            return False

        return self.call(change)

    def unset_shortcut(self) -> None:
        if self.shortcut:
            unregister_hotkey(self.window)
            self.shortcut = None

    # ---- the icon

    def data(self, flags: int, info: str = "") -> _Notify:
        data = _Notify()
        data.size, data.window, data.id, data.flags = ctypes.sizeof(data), self.window, 1, flags
        data.message, data.icon, data.tip = self.ICON_MESSAGE, self.icon, self.title[:127]
        data.info, data.info_title, data.info_flags = info[:255], self.title[:63], 1
        return data

    def set_icon(self, wanted: bool) -> bool:
        """Whether the icon is now as wanted."""
        def change() -> bool:
            self.icon_wanted = wanted
            if not wanted:
                self.drop_icon()
                return True
            self.tries = self.ICON_TRIES
            return self.add_icon()

        return self.call(change)

    def add_icon(self) -> bool:
        if not self.icon:
            small = user32.GetSystemMetrics(49)
            self.icon = user32.LoadImageW(None, self.icon_file, 1, small, small, 0x10)
        # Message, icon, tip.
        self.added = shell_notify(1, self.data(0x7)) or shell_notify(0, self.data(0x7))
        if self.added:
            user32.KillTimer(self.window, 3)
        else:
            user32.SetTimer(self.window, 3, 2000, None)
        return self.added

    def try_icon_again(self) -> None:
        self.tries -= 1
        if not self.icon_wanted or self.add_icon() or self.tries > 0:
            return
        user32.KillTimer(self.window, 3)
        # Without an icon a hidden window could not be found or quit.
        threading.Thread(target=self.app.icon_failed, daemon=True).start()

    def drop_icon(self) -> None:
        self.added = False
        user32.KillTimer(self.window, 3)
        if self.icon:
            shell_notify(2, self.data(0))
            user32.DestroyIcon(self.icon)
            self.icon = None

    def notice(self, text: str) -> bool:
        """A notification from the icon. False if there is no icon."""
        def told() -> bool:
            return self.added and shell_notify(1, self.data(0x10, text))

        return self.call(told)

    def menu(self) -> None:
        menu = user32.CreatePopupMenu()
        try:
            for number, label in MENU:
                user32.AppendMenuW(menu, 0 if number else 0x800, number, label or None)
            user32.SetMenuDefaultItem(menu, 1, 0)
            point = wintypes.POINT()
            user32.GetCursorPos(ctypes.byref(point))
            user32.SetForegroundWindow(self.window)  # else the menu stays when clicked away from
            chosen = user32.TrackPopupMenu(menu, 0x100 | 0x2, point.x, point.y, 0, self.window, None)
            user32.PostMessageW(self.window, 0, 0, 0)
        finally:
            user32.DestroyMenu(menu)
        self.chose(chosen)

    def chose(self, chosen: int) -> None:
        if chosen == 2:
            user32.SetTimer(self.window, 2, 250, None)  # once the menu is gone
            return
        action = {1: self.app.open_window, 3: self.app.open_options, 4: self.app.quit}.get(chosen)
        if action:
            threading.Thread(target=action, daemon=True).start()

    # ---- capturing

    def capture(self) -> None:
        """Freezes the monitor with the mouse and asks what to take. Only on the desk's thread."""
        if self.overlay or not self.app.begin_capture():
            return
        previous, hidden = None, []

        def restore(give_back: bool) -> None:
            for handle in reversed(hidden):
                show_window(handle, 8)
            if give_back and previous:  # the keyboard goes back to what had it, whoever's that is
                if previous in hidden:
                    time.sleep(0.1)  # until it is there again
                user32.SetForegroundWindow(previous)

        try:
            previous = user32.GetForegroundWindow()
            number, m = monitor_under_mouse()
            area = m["x"], m["y"], m["width"], m["height"]
            # This program's own windows would be in the way of what is behind them.
            hidden = own_windows(area)
            for handle in hidden:
                show_window(handle, 0)
            if hidden:
                time.sleep(SETTLE_SECONDS)
            shot = capture.within(capture.TIME_LIMIT, lambda: capture.screen(*area), capture.TOO_SLOW)
            if capture.blank(shot):
                raise capture.CaptureError(capture.PROTECTED)
            windows = capture.within(capture.TIME_LIMIT, lambda: windows_on(area), capture.TOO_SLOW)

            def done(answer: tuple) -> None:
                self.overlay = None
                kind = answer[0]
                if kind in ("cancel", "lost"):
                    restore(kind == "cancel")
                    self.app.capture_ended()
                    return
                _, box, handle, program = answer
                restore(False)
                self.taker = threading.Thread(target=self.take, args=(shot, number, kind, box, handle, program),
                                              daemon=True)
                self.taker.start()

            made = Overlay(area, shot, windows, m["dpi"], done)
            self.overlay = made if made.window else None  # it may have ended already
        except Exception as problem:
            restore(False)
            self.app.capture_ended()
            why = str(problem) if isinstance(problem, capture.CaptureError) else (
                f"The capture did not work ({type(problem).__name__})")
            threading.Thread(target=self.app.capture_failed, args=(why,), daemon=True).start()

    def take(self, shot, number, kind, box, handle, program) -> None:
        """Cuts what was picked from the frozen picture."""
        try:
            if kind == "window" and (capture._protected(handle) or capture.blank(shot, box)):
                raise capture.CaptureError(capture.PROTECTED)
            cut = shot if kind == "screen" else capture.crop(shot, box)
            name = (capture.program_name(program) if kind == "window"
                    else f"Screen {number + 1}" if kind == "screen" else "Area")
            self.app.captured({"name": name, "numbered": kind == "window", "png": capture.png(cut)})
        except capture.CaptureError as problem:
            self.app.capture_failed(str(problem))
        except Exception as problem:  # such as no memory for it; nothing of the picture is logged
            self.app.capture_failed(f"That picture could not be added ({type(problem).__name__})")
        finally:
            self.app.capture_ended()

    def handle(self, window, message, wparam, lparam) -> int:
        try:
            if message == self.CALL:
                while not self.calls.empty():
                    action, found, done = self.calls.get()
                    try:
                        found.append((action(), None))
                    except BaseException as problem:
                        found.append((None, problem))
                    done.set()
                return 0
            if message == 0x0312 and wparam == HOTKEY_ID:
                self.capture()
                return 0
            if message == 0x0113 and wparam == 2:
                user32.KillTimer(window, 2)
                self.capture()
                return 0
            if message == 0x0113 and wparam == 3:
                self.try_icon_again()
                return 0
            if message == self.ICON_MESSAGE:
                if lparam in (0x0202, 0x0405):  # left button up, a notice clicked
                    self.chose(1)
                elif lparam == 0x0205:
                    self.menu()
                return 0
            if self.window and message == getattr(self, "again", None):
                if self.icon_wanted:
                    self.icon, self.added = None, False  # the old one went with the old taskbar
                    self.tries = self.ICON_TRIES
                    self.add_icon()
                return 0
        except BaseException:
            traceback.print_exc()
            return 0
        return user32.DefWindowProcW(window, message, wparam, lparam)
