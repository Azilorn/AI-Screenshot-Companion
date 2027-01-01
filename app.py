"""AI-Screenshot-Companion.exe: the page in a window of its own. docs/design.md describes it.

Built by build.py. Run unbuilt with the build's Python:
    build/venv/Scripts/python.exe app.py [--sketch ID] [file.sketch]
"""

import argparse
import base64
import contextlib
import ctypes
import json
import os
import secrets
import shutil
import signal
import socket
import sys
import threading
import time
import traceback
import webbrowser
from pathlib import Path

sys.dont_write_bytecode = True
import capture
import claude
import control
import desktop
import server
import store

TITLE = store.NAME
MIN_SIZE = (380, 500)
FIRST_SHARE = 0.8  # of the screen
PAGE_SECONDS = 90  # for the page to save or change sketch; its own requests stop at 60
ERROR_ALREADY_EXISTS = 183
CAPTURE_DELAYS = (0, 3, 5)  # seconds, for opening a menu
SIGN_OUT_SECONDS = 4  # for a save while Windows waits; it shows its own screen after about 5
NO_ICON = "Windows did not show the icon by the clock, so closing the window quits."
# The name by the clock and of the "Start with Windows" entry: the test variant's are its own, and
# the uninstaller removes the entry by this name.
OWN_NAME = f"{store.NAME} Test" if store.TEST else store.NAME
TAKEN = "Another program already uses {}. Pick another shortcut in Options."
STILL_RUNNING = f"{store.NAME} is still running. To quit it, right-click this icon and choose Quit."


class Log:
    """Stands in for stdout and stderr, which a windowed program does not have."""

    def __init__(self, sketches: store.Store) -> None:
        self.sketches = sketches

    def write(self, text: str) -> int:
        if text:
            self.sketches.log(text)
        return len(text)

    def flush(self) -> None:
        pass

    def isatty(self) -> bool:
        return False


def message(text: str) -> None:
    ctypes.windll.user32.MessageBoxW(None, text, TITLE, 0x30 | 0x10000)  # warning, in front


def set_dpi_aware() -> None:
    """Per monitor, before any window: pywebview would settle for system-wide."""
    user32 = ctypes.windll.user32
    user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
    user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # per monitor, version 2


def only_instance(name: str) -> bool:
    """True for the first one; the mutex lives as long as the process."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    kernel32.CreateMutexW(None, False, name)
    return ctypes.get_last_error() != ERROR_ALREADY_EXISTS


def mutex_name(sketches: store.Store, port: int) -> str:
    return f"Local\\{store.NAME}-{port}-{sketches.key}"


def hand_over(sketches: store.Store, port: int, sketch_id: str | None, seconds: float = 30) -> bool:
    """Gives the first instance the sketch and brings it to the front."""
    deadline = threading.Event()
    timer = threading.Timer(seconds, deadline.set)
    timer.daemon = True
    timer.start()
    while not deadline.wait(0.2):
        window = control.running(sketches, port)
        if window and window.get("ready"):
            # Only the program the user just started may give the focus away.
            ctypes.windll.user32.AllowSetForegroundWindow(window["pid"])
            try:
                control.post(window, "/api/app/open", {"sketch": sketch_id})
            except store.StoreError as problem:
                message(str(problem))
            return True
    return False


def page_server(sketches: store.Store, port: int, token: str = "") -> server.SketchServer | None:
    """A new server for the page, or None to use this program's server already there."""
    def used(why: object) -> store.StoreError:
        return store.StoreError(
            f"Port {port} is used by another program, so {store.NAME} cannot start.\n\n"
            f"Close that program, or set PORT to another number.\n\n({why})")

    def there() -> None:
        """The window shows localhost, which may mean [::1]: nothing else may answer there."""
        try:
            socket.create_connection(("::1", port), timeout=3).close()
        except OSError:
            return
        if not control.sketch_server_on(sketches, port, host="::1"):
            raise used("on [::1]")

    if control.sketch_server_on(sketches, port):
        return there()
    try:
        return server.SketchServer(("127.0.0.1", port), sketches, both=True, token=token)
    except OSError as problem:
        if control.sketch_server_on(sketches, port):
            return there()  # it started just now
        raise used(problem) from None


def navigation(address: str, ours: str) -> str:
    """What the window does with a navigation: "stay" for its own page, "browser" for a web link,
    else "refuse"."""
    if address.startswith((ours, "blob:" + ours)):
        return "stay"
    return "browser" if address.lower().startswith(("http://", "https://")) else "refuse"


def fit_geometry(saved: dict | None, screens: list[tuple[int, int, int, int]]) -> dict:
    """Where the window goes. `screens` are work areas (x, y, width, height), primary first."""
    def on_screen(x: int, y: int, width: int) -> bool:
        # Enough of the title bar to take hold of it.
        return any(min(x + width, sx + sw) - max(x, sx) >= 100 and sy - 10 <= y <= sy + sh - 30
                   for sx, sy, sw, sh in screens)

    sx, sy, sw, sh = screens[0]
    width, height = round(sw * FIRST_SHARE), round(sh * FIRST_SHARE)
    place = {"x": sx + (sw - width) // 2, "y": sy + (sh - height) // 2,
             "width": width, "height": height, "maximized": False}
    saved = saved or {}

    def number(key: str) -> int:
        value = saved.get(key)
        return int(value) if type(value) in (int, float) and abs(value) < 100000 else place[key]

    x, y, w, h = (number(key) for key in ("x", "y", "width", "height"))
    w, h = w if w > 0 else width, h if h > 0 else height
    place["maximized"] = saved.get("maximized") is True
    if on_screen(x, y, w):
        place.update(x=x, y=y, width=w, height=h)
    else:  # its monitor is gone: same size, in the middle of the first one
        w, h = min(w, sw), min(h, sh)
        place.update(x=sx + (sw - w) // 2, y=sy + (sh - h) // 2, width=w, height=h)
    return place


class Window:
    """The window, and what the control server asks of it."""

    hidden = False  # closed to the clock: the program runs, its window is not shown
    ending = False
    by_windows = False  # the closing being handled was asked for by Windows signing out
    unsaved = False  # as the page last said
    desk = None  # desktop.Desk: the shortcut and the icon by the clock
    problem = ""  # why the shortcut is not registered

    def __init__(self, sketches: store.Store, url: str, own_pages: bool = True,
                 token: str = "", background: bool = False) -> None:
        import webview

        self.sketches = sketches
        self.url = url
        self.token = token  # in the page this process serves; every call of the bridge brings it
        self.starting = threading.Lock()
        self.ready = threading.Event()
        self.may_close = False
        self.saving = threading.Lock()
        self.queue = threading.Lock()  # for `pending`
        self.pending = None  # asked for while converting, to be shown when that is done
        self.capturing = threading.Lock()  # held while the window is out of the way
        self.pictures: list[dict] = []  # captured by the shortcut, for the page to take
        self.taking = threading.Lock()  # for `pictures`
        self.hidden = background
        self.window = webview.create_window(
            TITLE, url, min_size=MIN_SIZE, background_color="#16171a", text_select=True,
            maximized=(sketches.window_geometry() or {}).get("maximized") is True, hidden=background)
        self.window.events.before_show += self.on_before_show
        self.window.events.loaded += self.on_loaded
        self.window.events.closing += self.on_closing

        # Capturing and picking a file exist only here, never as a route or a command. Nothing is
        # offered to pages another process serves, which could be anybody's.
        if own_pages:
            self.window.expose(self.capture_list, self.capture_take, self.open_sketch, self.save_copy,
                               self.claude_state, self.claude_connect, self.claude_disconnect,
                               self.claude_poll, self.claude_send, self.claude_cancel,
                               self.claude_send_again, self.claude_start, self.claude_open,
                               self.claude_run, self.claude_show, self.claude_browse,
                               self.capture_pending, self.page_dirty, self.options_get, self.options_set)

    # ---- the page's bridge, each on a thread of its own

    def ours(self, token: object) -> None:
        """Refuses a call from a page that is not this program's."""
        known = self.token and isinstance(token, str) and secrets.compare_digest(
            token.encode("utf-8", "replace"), self.token.encode())
        if not known or not str(self.window.get_current_url() or "").startswith(self.url.split("?")[0]):
            raise capture.CaptureError("Only the program's own page can do that")

    def answer(self, token: object, action) -> dict:
        """What `action` gives, or why not. Nothing of a capture goes into the log, so only the
        kind of an unforeseen error is kept."""
        try:
            self.ours(token)
            return action()
        except (capture.CaptureError, store.StoreError) as problem:
            return {"error": str(problem)}
        except Exception as problem:
            print(f"A call from the page failed: {type(problem).__name__}", file=sys.stderr)
            return {"error": f"That did not work ({type(problem).__name__})"}

    def open_sketch(self, token: str) -> dict:
        """The page's Open button: the Open window of Windows. {"id"} of the chosen sketch, or {}."""
        def chosen() -> dict:
            import webview

            folder = self.sketches.sketch_folder
            folder.mkdir(parents=True, exist_ok=True)
            found = self.window.create_file_dialog(webview.FileDialog.OPEN, directory=str(folder),
                                                   file_types=(f"Sketches (*{store.SUFFIX})",))
            return {"id": self.sketches.open_file(found[0])} if found else {}

        return self.answer(token, chosen)

    def save_copy(self, token: str, work: dict, pictures: dict) -> dict:
        """For work that cannot be saved in the data folder: the Save window of Windows.
        {"file"} where it went, or {}. `pictures` are base64, by the names the pages use."""
        def saved() -> dict:
            import webview

            name = store.file_stem(str(work.get("title", "")), self.sketches.sketch_folder)
            found = self.window.create_file_dialog(webview.FileDialog.SAVE, save_filename=name + store.SUFFIX,
                                                   file_types=(f"Sketches (*{store.SUFFIX})",))
            if not found:
                return {}
            data = {key: base64.b64decode(value) for key, value in pictures.items()}
            path = found if isinstance(found, str) else found[0]
            return {"file": str(self.sketches.save_copy(path, work, data))}

        return self.answer(token, saved)

    # Only here, as capturing is: an AI cannot connect itself.
    def claude_state(self, token: str) -> dict:
        """The settings file, what Connect would add to it, and whether it is there."""
        return self.answer(token, claude.settings_state)

    def claude_connect(self, token: str, stamp: str) -> dict:
        """Adds the hooks, if the file is still the one that was shown."""
        def connect() -> dict:
            claude.change_settings(True, str(stamp))
            self.sketches.close_to_hooks(False)
            return claude.settings_state()

        return self.answer(token, connect)

    def claude_disconnect(self, token: str) -> dict:
        def disconnect() -> dict:
            claude.disconnect(self.sketches)
            return claude.settings_state()

        return self.answer(token, disconnect)

    # Sessions are listed and sent to only here, never by a route: the message a session gets says
    # that the person pressed Send.
    def claude_poll(self, token: str, sketch_id: str | None, project: str | None = None,
                    follow: str | None = None) -> dict:
        """The open sessions, how far the sketch's sends got, every send still in the line, which
        sessions took another's place at a /clear, and where a new session can be started.
        `project` is the folder chosen for one, and `follow` the reference of a start whose session
        the page wants to know."""
        def polled() -> dict:
            self.sketches.settle()
            sessions = claude.open_sessions(self.sketches)
            idle = claude.unattended(sessions)
            followed = self.sketches.start(follow)
            connected = claude.connected()
            return {"followed": followed.get("session") if followed else None,
                    "sessions": sessions,
                    "sends": self.sketches.delivery(store.check_id(sketch_id), idle, connected)
                    if sketch_id else {},
                    "line": self.sketches.waiting_sends(idle), "moved": self.sketches.moved_sessions(),
                    "start": {"offered": claude.link_program(), "program": bool(claude.claude_program()),
                              "connected": connected, "unjoined": self.sketches.unjoined_start(connected),
                              "projects": claude.projects(self.sketches, project)}}

        return self.answer(token, polled)

    def claude_send(self, token: str, sketch_id: str, body: dict) -> dict:
        def sent() -> dict:
            if not isinstance(body, dict) or not any(
                    each["id"] == body.get("session") and each["joined"]
                    for each in claude.open_sessions(self.sketches)):
                raise store.StoreError("That Claude session has closed, or has not joined yet", 409)
            return self.sketches.send(store.check_id(sketch_id), body)

        return self.answer(token, sent)

    # A link is opened and a session started only from here, by the person's clicks.
    def claude_start(self, token: str, sketch_id: str, body: dict) -> dict:
        """Saves the send and starts a new session in `body["folder"]`, to be named `body["name"]`:
        by itself in a window of its own (`body["auto"]`, with Remote Control if `body["remote"]`),
        else by opening the link. Where that fails, the send is saved all the same."""
        def started() -> dict:
            if not isinstance(body, dict):
                raise store.StoreError("Nothing to send")
            auto = body.get("auto") is True
            if auto and not claude.claude_program():
                raise store.StoreError("Claude Code for the terminal was not found", 409)
            if not auto and not claude.link_program():
                raise store.StoreError("No program on this computer opens claude: links", 409)
            folder = str(claude.project_folder(body.get("folder")))
            name = store.session_name(body.get("name", ""))
            if auto:
                name = name.lstrip("- ")  # it would be taken for a flag
            request = {key: body.get(key) for key in ("choice", "notes", "pages")}
            start = {"folder": folder, "name": name, "seen": claude.connected()}
            if auto:
                start.update(auto=True, remote=body.get("remote") is True)
            # "this": the session that reads the brief is the new one, and starts no other.
            answer = self.sketches.send(store.check_id(sketch_id), {**request, "target": "this"}, start=start)
            # The send is saved: nothing from here on may make the page say that it was not.
            with contextlib.suppress(OSError, store.StoreError):
                self.sketches.add_project(folder)
            try:
                (claude.run_start if auto else claude.open_start)(self.sketches, answer["start"])
            except (OSError, ValueError, store.StoreError) as problem:
                answer["problem"] = str(problem)
            answer["auto"] = auto
            answer["state"] = "ended" if auto else "opened"
            with contextlib.suppress(OSError, store.StoreError):
                sends = self.sketches.delivery(sketch_id, connected=claude.connected())
                answer["state"] = sends[str(answer["send"])]["state"]
            return answer

        def once() -> dict:
            # One press starts one session, also if the click comes twice.
            if not self.starting.acquire(blocking=False):
                raise store.StoreError("A session is being started", 409)
            try:
                return started()
            finally:
                self.starting.release()

        return self.answer(token, once)

    def claude_open(self, token: str, ref: str) -> dict:
        def opened() -> dict:
            claude.open_start(self.sketches, ref)
            return {}

        return self.answer(token, opened)

    def claude_run(self, token: str, ref: str) -> dict:
        """Try again: for a start whose session is not running."""
        def again() -> dict:
            claude.run_start(self.sketches, ref)
            return {}

        return self.answer(token, again)

    def claude_show(self, token: str, ref: str) -> dict:
        def shown() -> dict:
            claude.show_window(self.sketches, ref)
            return {}

        return self.answer(token, shown)

    def claude_browse(self, token: str) -> dict:
        """The folder window of Windows. {"folder"} for the chosen one, or {}."""
        def chosen() -> dict:
            import webview

            found = self.window.create_file_dialog(webview.FileDialog.FOLDER)
            if not found:
                return {}
            return {"folder": str(claude.project_folder(found if isinstance(found, str) else found[0]))}

        return self.answer(token, chosen)

    def claude_cancel(self, token: str, sketch_id: str, number: int) -> dict:
        def cancelled() -> dict:
            self.sketches.cancel(store.check_id(sketch_id), number)
            return {}

        return self.answer(token, cancelled)

    def claude_send_again(self, token: str, sketch_id: str, number: int) -> dict:
        def again() -> dict:
            self.sketches.send_again(store.check_id(sketch_id), number)
            return {}

        return self.answer(token, again)

    def capture_list(self, token: str) -> dict:
        """The windows and screens that can be captured."""
        def listed() -> dict:
            found = capture.within(capture.TIME_LIMIT, capture.windows, capture.TOO_SLOW)
            small = capture.previews([each["id"] for each in found])
            for each in found:
                picture = small.get(each["id"])
                each["preview"] = picture and base64.b64encode(picture).decode("ascii")
            return {"windows": found, "screens": [{"width": m["width"], "height": m["height"],
                                                   "primary": m["primary"]} for m in capture.monitors()]}

        return self.answer(token, listed)

    def capture_take(self, token: str, kind: str, which: object, delay: int = 0) -> dict:
        """One picture: of window `which`, of monitor number `which` or "all" for "screen", and of
        a whole monitor for "area", from which the page then cuts."""
        def target():
            """What takes the picture, its page name, and what to say if it takes too long. Checked
            before the window moves."""
            if kind == "window":
                for each in capture.within(capture.TIME_LIMIT, capture.windows, capture.TOO_SLOW):
                    if each["id"] == which:
                        if not capture.responding(which):
                            raise capture.CaptureError(capture.NOT_RESPONDING)
                        # Not the title, which a web page can choose.
                        return ((lambda: capture.window(which)), capture.program_name(each["program"]),
                                capture.NOT_RESPONDING)
                raise capture.CaptureError("That window has closed or been minimised")
            screens = capture.monitors()
            if kind == "screen" and which == "all":
                return (lambda: capture.screen(*capture.all_screens())), "All screens", capture.TOO_SLOW
            if kind in ("screen", "area") and type(which) is int and 0 <= which < len(screens):
                m = screens[which]
                box = m["x"], m["y"], m["width"], m["height"]
                return (lambda: capture.screen(*box)), f"Screen {which + 1}", capture.TOO_SLOW
            raise capture.CaptureError("That screen is not there")

        def taken() -> dict:
            if delay not in CAPTURE_DELAYS:
                raise capture.CaptureError("The delay is 0, 3 or 5 seconds")
            take, name, late = target()
            shot = self.out_of_the_way(take, delay, late)
            data = capture.png(shot)
            if len(data) > store.MAX_BYTES:
                raise capture.CaptureError("That picture is over 32 MB")
            return {"name": name, "numbered": kind == "window", "width": shot[0], "height": shot[1],
                    "image": base64.b64encode(data).decode("ascii")}

        return self.answer(token, taken)

    # Only here, as capturing is: no route or command reaches the options, or learns of a capture.
    def capture_pending(self, token: str) -> dict:
        """What the shortcut has captured since the page last took it."""
        def pending() -> dict:
            with self.taking:
                pictures, self.pictures = self.pictures, []
            return {"pictures": pictures}

        return self.answer(token, pending)

    def page_dirty(self, token: str, unsaved: bool) -> dict:
        """Told by the page, as it cannot be asked while Windows signs out."""
        def noted() -> dict:
            self.unsaved = unsaved is True
            return {}

        return self.answer(token, noted)

    def chosen_options(self) -> dict:
        """The options, with the first shortcut in place of one that may not be used."""
        options = self.sketches.options()
        try:
            desktop.parse(options["shortcut"])
        except ValueError:
            options["shortcut"] = desktop.DEFAULT_SHORTCUT
        return options

    def options_view(self) -> dict:
        options = self.chosen_options()
        note = NO_ICON if self.desk and options["keep"] and not self.desk.added else ""
        return {"note": note, "shortcut_on": options["shortcut_on"], "shortcut": options["shortcut"], "keep": options["keep"],
                "startup": store.FROZEN and desktop.startup(OWN_NAME),
                "startup_offered": store.FROZEN, "problem": self.problem}

    def options_get(self, token: str) -> dict:
        return self.answer(token, self.options_view)

    def options_set(self, token: str, changes: dict) -> dict:
        def chosen() -> dict:
            if self.desk is None or not isinstance(changes, dict):
                raise store.StoreError("The options cannot be changed here")
            options = self.chosen_options()
            for key in ("shortcut_on", "keep"):
                if type(changes.get(key)) is bool:
                    options[key] = changes[key]
            if "shortcut" in changes:
                try:
                    desktop.parse(changes["shortcut"])
                except ValueError as problem:
                    raise store.StoreError(str(problem)) from None
                options["shortcut"] = changes["shortcut"]
            if not self.desk.set_shortcut(options["shortcut"] if options["shortcut_on"] else None):
                # The one before stays, on screen and in the file.
                return {**self.options_view(), "problem": TAKEN.format(desktop.spoken(options["shortcut"]))}
            self.problem = ""
            self.sketches.set_options(options)
            self.desk.set_icon(options["keep"])
            wanted = changes.get("startup")
            try:
                if wanted is False or not options["keep"]:
                    desktop.set_startup(OWN_NAME, None)
                elif wanted is True and store.FROZEN:
                    desktop.set_startup(OWN_NAME, f'"{sys.executable}" --background')
            except OSError as problem:
                raise store.StoreError(f"Windows did not let that be changed: {problem}") from None
            return self.options_view()

        return self.answer(token, chosen)

    def out_of_the_way(self, take, delay: int, late: str = capture.TOO_SLOW):
        """Hides the window, waits, takes the picture, and always brings the window back: a picture
        that takes too long, such as of a program that stopped answering, is given up."""
        if not self.capturing.acquire(blocking=False):
            raise capture.CaptureError("A capture is already being taken")
        try:
            self.show(False)
            time.sleep(delay + capture.SETTLE_SECONDS)
            return capture.within(capture.TIME_LIMIT, take, late)
        finally:
            try:
                self.show(True)
            finally:
                self.capturing.release()

    def show(self, shown: bool) -> None:
        def change() -> None:
            user32 = ctypes.windll.user32
            handle = ctypes.c_void_p(self.window.native.Handle.ToInt64())
            user32.ShowWindow(handle, 5 if shown else 0)

        self.on_window_thread(change)
        if shown:
            self.front()

    # ---- for desktop.Desk, never on the window's thread

    def start_desk(self) -> None:
        """The shortcut and the icon by the clock, as the options say."""
        self.desk = desktop.Desk(self, OWN_NAME, str(store.SOURCE / "companion.ico"))
        self.desk.start()
        options = self.chosen_options()
        self.desk.set_icon(options["keep"])
        if options["shortcut_on"] and not self.desk.set_shortcut(options["shortcut"]):
            self.problem = TAKEN.format(desktop.spoken(options["shortcut"]))
            self.desk.notice(self.problem)

    def keeps(self) -> bool:
        """Whether closing the window leaves the program running by the clock."""
        # Only with the icon really there: else there would be no way back to the program, or out.
        return self.desk is not None and self.sketches.options()["keep"] and self.desk.added

    def begin_capture(self) -> bool:
        """False while there is something a capture must not get between. Else holds `capturing`
        until capture_ended()."""
        if not self.ready.is_set() or self.ending or self.saving.locked() or self.sketches.converting() is not None:
            return False
        return self.capturing.acquire(blocking=False)

    def capture_ended(self) -> None:
        self.capturing.release()

    def icon_failed(self) -> None:
        """No icon by the clock after all: a window that was hidden comes back."""
        if self.hidden and not self.ending:
            self.open_window()

    def captured(self, picture: dict) -> None:
        """A picture the person took with the shortcut: the window comes, and the page adds it."""
        if self.ending:
            return
        if len(picture["png"]) > store.MAX_BYTES:
            self.capture_failed("That picture is over 32 MB, so nothing was added")
            return
        with self.taking:
            self.pictures.append({"name": picture["name"], "numbered": picture["numbered"],
                                  "image": base64.b64encode(picture["png"]).decode("ascii")})
        self.front()
        self.tell_page("appCaptured")

    def capture_failed(self, why: str) -> None:
        """Said where it is seen: in the window, brought to the front, until it is read."""
        if self.ending:
            return
        self.front()
        self.window.evaluate_js(f"typeof captureFailed === 'function' && captureFailed({json.dumps(why)}); true")

    def tell_page(self, function: str) -> None:
        self.window.evaluate_js(f"typeof {function} === 'function' && {function}(); true")

    def open_window(self) -> None:
        if self.ready.wait(PAGE_SECONDS):
            self.to_front()

    def open_options(self) -> None:
        self.open_window()
        self.tell_page("openOptions")

    def quit(self) -> None:
        """Quit, from the icon by the clock."""
        try:
            self.end_by_command()
        except store.StoreError as problem:
            print(problem, file=sys.stderr)
            self.front()
            self.say(str(problem))

    def say(self, text: str) -> None:
        self.window.evaluate_js("document.querySelectorAll('dialog[open]').forEach((d) => d.close());"
                                f"question({json.dumps(text)}, [['OK', true]]); true")

    def save_for_windows(self, saved: list) -> None:
        try:
            with self.saving:
                self.save()
            saved.append(True)
        except store.StoreError as problem:
            print(problem, file=sys.stderr)
            self.front()
            self.say(str(problem))

    # ---- on the window's own thread

    def on_form_closing(self, sender, args) -> None:
        """After on_closing. Windows signing out is let through once everything is saved. Nothing
        is ended or remembered here: Windows ends the program if the sign-out goes ahead, and if
        another program stops it, this one goes on as before."""
        from System.Windows.Forms import CloseReason

        if args.CloseReason != CloseReason.WindowsShutDown:
            return
        self.by_windows = True  # before anything lets start_closing run
        if not self.unsaved:
            args.Cancel = False
            return
        # The page saves through this thread, so it must keep taking messages while Windows waits.
        saved: list = []
        saving = threading.Thread(target=self.save_for_windows, args=(saved,), daemon=True)
        saving.start()
        deadline = time.monotonic() + SIGN_OUT_SECONDS
        while saving.is_alive() and time.monotonic() < deadline:
            self.pump()
            time.sleep(0.01)
        args.Cancel = not saved

    def pump(self) -> None:
        from System.Windows.Forms import Application

        Application.DoEvents()

    def later(self, action) -> None:
        """Runs `action` on this thread once what is being handled now is done."""
        from System import Action

        self.window.native.BeginInvoke(Action(action))

    def start_closing(self) -> None:
        if self.by_windows:  # on_form_closing has seen to it
            self.by_windows = False
            return
        threading.Thread(target=self.close_by_hand, daemon=True).start()

    def on_before_show(self) -> None:
        from System.Drawing import Rectangle
        from System.Windows.Forms import FormStartPosition, FormWindowState, Screen

        form = self.window.native
        form.FormClosing += self.on_form_closing  # pywebview's own is there already
        screens = sorted(Screen.AllScreens, key=lambda s: not s.Primary)
        areas = [(a.X, a.Y, a.Width, a.Height) for a in (s.WorkingArea for s in screens)]
        place = fit_geometry(self.sketches.window_geometry(), areas)
        form.WindowState = FormWindowState.Normal
        form.StartPosition = FormStartPosition.Manual
        form.Bounds = Rectangle(place["x"], place["y"], place["width"], place["height"])
        if place["maximized"]:
            form.WindowState = FormWindowState.Maximized

    def remember_geometry(self) -> None:
        from System.Windows.Forms import FormWindowState

        form = self.window.native
        bounds = form.Bounds if form.WindowState == FormWindowState.Normal else form.RestoreBounds
        maximized = form.WindowState == FormWindowState.Maximized
        if form.WindowState == FormWindowState.Minimized:
            previous = self.sketches.window_geometry() or {}
            maximized = bool(previous.get("maximized"))
        self.sketches.set_window_geometry({"x": bounds.X, "y": bounds.Y, "width": bounds.Width,
                                           "height": bounds.Height, "maximized": maximized})

    def on_closing(self):
        """False keeps the window open. The page must not be asked anything from here."""
        try:
            self.remember_geometry()
        except Exception:
            traceback.print_exc()
        if self.may_close or not self.ready.is_set():
            return True
        self.later(self.start_closing)  # by then it is known whether Windows asked
        return False

    # ---- on other threads

    def on_loaded(self) -> None:
        try:
            self.on_window_thread(self.set_up_web_view)
        except Exception:
            traceback.print_exc()
        self.ready.set()

    def on_window_thread(self, action) -> None:
        from System import Action

        self.window.native.Invoke(Action(action))

    def set_up_web_view(self) -> None:
        if getattr(self, "set_up", False):
            return
        self.set_up = True
        from Microsoft.Web.WebView2.Core import CoreWebView2PermissionKind, CoreWebView2PermissionState

        view = self.window.native.browser.webview
        # The page has its own size setting; the browser's zoom would fight it.
        view.CoreWebView2.Settings.IsZoomControlEnabled = False
        ours = self.url.split("/?")[0].rstrip("/") + "/"

        def allow_clipboard(_, args) -> None:
            if args.PermissionKind == CoreWebView2PermissionKind.ClipboardRead \
                    and str(args.Uri).startswith(ours):
                args.State = CoreWebView2PermissionState.Allow

        def stay(_, args) -> None:
            """A dropped or clicked link never takes the window away from its page."""
            address = str(args.Uri)
            found = navigation(address, ours)
            if found != "stay":
                args.Cancel = True
            if found == "browser":
                webbrowser.open(address)

        self.permission_handler, self.navigation_handler = allow_clipboard, stay
        view.CoreWebView2.PermissionRequested += allow_clipboard
        view.CoreWebView2.NavigationStarting += stay  # of the main frame

    def page(self, expression: str) -> object:
        """What a promise in the page resolves to."""
        done = threading.Event()
        found: list = []

        def answered(value) -> None:
            found.append(value)
            done.set()

        self.window.evaluate_js(
            f"(async () => {expression})().then((value) => ({{value}}),"
            " (error) => ({error: String((error && error.message) || error)}))", answered)
        if not done.wait(PAGE_SECONDS):
            raise store.StoreError("The window did not answer", 504)
        value = found[0]
        if isinstance(value, str):
            value = json.loads(value)
        if "error" in value:
            raise store.StoreError(value["error"], 409)
        return value.get("value")

    def save(self) -> None:
        try:
            # A page that is not ours, such as an error page, has nothing to save.
            self.page("typeof appSave === 'function' && appSave()")
        except store.StoreError as problem:
            raise store.StoreError(f"Not saved, so {store.NAME} stays open: {problem}", problem.status) from None

    def status(self) -> dict:
        current = self.pending  # what it is about to show, while converting
        if current is None and self.ready.is_set():
            current = self.window.evaluate_js("typeof doc === 'object' ? doc.id : null")
        return {"window": True, "ready": self.ready.is_set(), "sketch": current, "hidden": self.hidden}

    def open(self, sketch_id: str | None) -> None:
        if not self.ready.wait(PAGE_SECONDS):
            raise store.StoreError("The window is not ready", 504)
        with self.queue:
            later = self.sketches.converting() is not None
            if later and sketch_id is not None:
                self.pending = sketch_id  # the command must not fail, or wait that long
        if sketch_id is not None and not later:
            with self.saving:
                self.page(f"appOpen({json.dumps(sketch_id)})")
        self.to_front()

    def converted(self) -> None:
        """Shows what was asked for while the sketches were being converted."""
        with self.queue:
            sketch_id, self.pending = self.pending, None
        if sketch_id is not None:
            try:
                self.open(sketch_id)
            except store.StoreError as problem:
                print(problem, file=sys.stderr)

    def to_front(self) -> None:
        with self.capturing:  # not back into a picture that is being taken
            self.front()

    def front(self) -> None:
        """Brings the window to the front, also back from the clock."""
        was, self.hidden = self.hidden, False

        def front() -> None:
            if was:
                self.window.native.Show()
            user32 = ctypes.windll.user32
            handle = ctypes.c_void_p(self.window.native.Handle.ToInt64())
            if user32.IsIconic(handle):
                user32.ShowWindow(handle, 9)  # restore
            user32.SetForegroundWindow(handle)
            for above in (-1, -2):  # on top and off again, if the focus was refused
                user32.SetWindowPos(handle, ctypes.c_void_p(above), 0, 0, 0, 0, 0x43)

        self.on_window_thread(front)
        if was:
            self.tell_page("appShown")

    def to_clock(self) -> None:
        """Hides the window of a saved sketch; the program goes on."""
        self.tell_page("appToClock")
        self.hidden = True
        self.on_window_thread(lambda: self.window.native.Hide())
        options = self.sketches.options()
        if not options["told"] and self.desk.notice(STILL_RUNNING):
            self.sketches.set_options({**options, "told": True})

    def close(self) -> dict:
        """By command: what closing the window does. Saves or raises, never forces."""
        if not self.ready.wait(PAGE_SECONDS):
            raise store.StoreError("The window is not ready", 504)
        if not self.keeps():
            return self.end_by_command()
        with self.saving:
            if not self.hidden:
                self.save()
                self.to_clock()
        return {"hidden": True}

    def wait_for_capture(self) -> None:
        """Lets a picture that is being cut out arrive, so that the save holds it."""
        taker = getattr(self.desk, "taker", None)
        if isinstance(taker, threading.Thread) and taker is not threading.current_thread():
            taker.join(10)

    def end_by_command(self) -> dict:
        """Ends the program, for shutdown and Quit. Saves or raises, and then shows the window."""
        if not self.ready.wait(PAGE_SECONDS):
            raise store.StoreError("The window is not ready", 504)
        self.wait_for_capture()
        with self.saving:
            try:
                self.save()
            except store.StoreError:
                if self.hidden:
                    self.front()
                raise
            self.may_close = self.ending = True
        # After the answer has gone out.
        threading.Timer(0.3, self.window.destroy).start()
        return {"closing": True}

    def close_by_hand(self) -> None:
        if not self.saving.acquire(blocking=False):
            return  # already closing
        try:
            self.wait_for_capture()
            self.save()
            if self.keeps():
                self.to_clock()
            else:
                self.may_close = self.ending = True
                self.window.destroy()
        except store.StoreError as problem:
            print(problem, file=sys.stderr)
            self.front()
            self.say(str(problem))
        finally:
            self.saving.release()


# Folders of the web view that can hold bytes of pictures the page had, one of which may since have
# been hidden. Its settings are kept.
LEFTOVERS = ("blob_storage", "Cache")


def clear_leftovers(folder: Path) -> None:
    if not folder.is_dir() or store.is_link(folder):
        return
    for path in [path for name in LEFTOVERS for path in folder.rglob(name)]:
        if path.is_dir() and not store.is_link(path):
            shutil.rmtree(path, ignore_errors=True)


def run(sketches: store.Store, port: int, sketch_id: str | None, background: bool = False) -> int:
    token = secrets.token_hex(32)
    pages = page_server(sketches, port, token)
    servers = [pages] if pages else []
    serving = []
    window = None
    try:
        import webview

        webview.settings["ALLOW_DOWNLOADS"] = True
        query = f"?sketch={sketch_id}" if sketch_id else ""
        window = Window(sketches, f"http://localhost:{port}/{query}", own_pages=pages is not None,
                        token=token, background=background and pages is not None)
        servers.append(server.SketchServer(("127.0.0.1", 0), sketches, app=window))
        # Before the page can ask. It shows how far this is while the window is up.
        sketches.convert_in_background(window.converted)
        sketches.close_to_hooks(False)  # an update that closed them is over
        for each in servers:
            threading.Thread(target=each.serve_forever, daemon=True).start()
            serving.append(each)
        sketches.set_app_state(port, {"pid": os.getpid(), "control": servers[-1].server_address[1]})
        clear_leftovers(sketches.root / "webview")  # what a program that was ended left
        if pages is not None:  # the page must be this program's, to take what is captured
            try:
                window.start_desk()
            except OSError:
                traceback.print_exc()
        webview.start(private_mode=False, storage_path=str(sketches.root / "webview"))
        clear_leftovers(sketches.root / "webview")
    finally:
        if window and window.desk:
            window.ending = True
            window.desk.stop()
        sketches.set_app_state(port, None)
        for each in servers:
            if each in serving:
                each.shutdown()  # waits for ever on one that never served
            each.server_close()
    return 0


def main(argv: list[str] | None = None) -> int:
    set_dpi_aware()
    try:
        sketches = store.Store()
        sketches.reach()
    except (store.StoreError, OSError) as problem:
        message(str(problem))  # before the log, which lives in that folder
        return 1
    sys.stdout = sys.stderr = Log(sketches)
    try:
        parser = argparse.ArgumentParser(prog=store.NAME)
        parser.add_argument("--sketch", metavar="ID")
        parser.add_argument("file", nargs="?", help=f"a {store.SUFFIX} file, as from a double-click")
        parser.add_argument("--background", action="store_true",
                            help="start by the clock, with no window, as when Windows starts")
        args = parser.parse_args(argv)
        if args.sketch is not None:
            store.check_id(args.sketch)
        port = store.port()
        sketch_id = args.sketch
        if args.file is not None:
            try:
                sketch_id = sketches.open_file(args.file)
            except store.StoreError as problem:
                print(problem, file=sys.stderr)
                message(str(problem))  # and the window still comes, or comes to the front
        if args.background and not sketches.options()["keep"]:
            return 0  # there would be nothing to see, and no way to quit
        if not only_instance(mutex_name(sketches, port)):
            if args.background:
                return 0  # it runs already: nothing comes to the front
            if hand_over(sketches, port, sketch_id):
                return 0
            message(f"{store.NAME} is already running but does not answer.")
            return 1
        sketches.tidy()
        signal.signal(signal.SIGTERM, lambda number, frame: sys.exit(128 + number))
        return run(sketches, port, sketch_id, args.background)
    except store.StoreError as problem:
        print(problem, file=sys.stderr)
        message(str(problem))
        return 1
    except SystemExit:
        raise
    except BaseException as problem:
        traceback.print_exc()
        message(f"{store.NAME} stopped: {problem}\n\nSee {sketches.root / 'app.log'}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
