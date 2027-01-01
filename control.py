"""Talking to a running window: used by companion.py and by a second start of app.py.

The window (app.py) keeps a second server on a port of its own and writes it to
app-<PORT>.json in the data folder, so it can be reached even when the page server is another process.
"""

import ctypes
import http.client
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import store

READY_SECONDS = 45  # a first start unpacks WebView2 data
SAVE_SECONDS = 100  # longer than the window waits for the page to save
WAITING = "is waiting by the clock"  # what status says then; installer.iss looks for it


def request(port: int, method: str, path: str, data: dict | None = None,
            timeout: float = 3, host: str = "127.0.0.1") -> tuple[int, dict]:
    """(status, JSON answer) from this computer. OSError when nothing answers in kind."""
    connection = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        body = None if data is None else json.dumps(data).encode("ascii")
        headers = {} if data is None else {"Content-Type": "application/json"}
        connection.request(method, path, body, headers)
        answer = connection.getresponse()
        found = json.loads(answer.read().decode("utf-8"))
        if not isinstance(found, dict):
            raise ValueError("not an object")
        return answer.status, found
    except (ValueError, http.client.HTTPException) as problem:
        raise OSError(f"Not an answer from {store.NAME}: {problem}") from None
    finally:
        connection.close()


def sketch_server_on(sketches: store.Store, port: int, timeout: float = 3,
                     host: str = "127.0.0.1") -> bool:
    """Whether this data folder's program serves the port. Raises if one with another data folder
    does, such as another Windows user's."""
    try:
        status, found = request(port, "GET", "/api/app", timeout=timeout, host=host)
    except OSError:
        return False
    if status != 200 or found.get("app") != "ai-screenshot-companion":
        return False
    if found.get("data") != sketches.key:
        raise store.StoreError(
            f"Another {store.NAME} uses port {port}: one with a different data folder, such as another "
            "Windows user's. Close it, or set PORT to another number.", 409)
    return True


def running(sketches: store.Store, port: int) -> dict | None:
    """The window for this port: {"pid", "control", "ready", "sketch"}, or None."""
    state = sketches.app_state(port)
    if not state:
        return None
    try:
        status, found = request(state["control"], "GET", "/api/app", timeout=10)
    except (OSError, KeyError, TypeError):
        return None
    # A stale file can point at a port that something else holds by now.
    if (status != 200 or found.get("pid") != state.get("pid") or not found.get("window")
            or found.get("data") != sketches.key):
        return None
    return {**found, "control": state["control"]}


def post(window: dict, path: str, data: dict) -> dict:
    try:
        status, answer = request(window["control"], "POST", path, data, SAVE_SECONDS)
    except OSError as problem:
        raise store.StoreError(f"{store.NAME} did not answer: {problem}", 502) from None
    if status != 200:
        raise store.StoreError(answer.get("error") or f"{store.NAME} answered {status}", status)
    return answer


def window_command() -> list[str]:
    """What starts the window: the window program beside this one, or app.py from source."""
    if os.name != "nt":
        raise store.StoreError(f"The {store.NAME} window needs Windows. Use: python server.py")
    if store.FROZEN:
        return [str(Path(sys.executable).with_name(f"{store.NAME}.exe"))]
    python = store.SOURCE / "build" / "venv" / "Scripts" / "pythonw.exe"
    if not python.is_file():
        raise store.StoreError("The window's packages are missing. Run: python build.py --no-installer")
    return [str(python), str(store.SOURCE / "app.py")]


def start_detached(command: list[str]) -> subprocess.Popen:
    """A program that outlives this command and holds none of its pipes."""
    flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    options = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL,
               "stderr": subprocess.DEVNULL, "close_fds": True}
    try:
        # Also leaves a job that would end it together with the shell that ran this.
        return subprocess.Popen(command, creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB,
                                **options)
    except PermissionError:
        return subprocess.Popen(command, creationflags=flags, **options)


def open_window(sketches: store.Store, port: int, sketch_id: str | None) -> str:
    if sketch_id is not None:
        sketches.expect(sketch_id)
    window = running(sketches, port)
    if window:
        post(window, "/api/app/open", {"sketch": sketch_id})
    else:
        sketch_server_on(sketches, port)  # another's: say so here, not only in a message box
        process = start_detached([*window_command(), *(["--sketch", sketch_id] if sketch_id else [])])
        deadline = time.monotonic() + READY_SECONDS
        while not (window and window.get("ready")):
            # 0 means it handed over to another start, which is still to be waited for.
            if process.poll() not in (None, 0) or time.monotonic() > deadline:
                raise store.StoreError(f"{store.NAME} did not start. See {sketches.root / 'app.log'}")
            time.sleep(0.2)
            window = running(sketches, port)
    window = running(sketches, port) or window
    if sketch_id is not None and any(each.name == sketch_id for each in sketches.old_folders()):
        return f"{store.NAME} is open and converting your sketches. {sketch_id} opens when that is done."
    return f"{store.NAME} is open ({window.get('sketch') or 'new sketch'})."


def wait_for_exit(pid: int):
    """A function that waits up to N seconds for the process to end, taken while it lives."""
    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.OpenProcess.restype = ctypes.c_void_p
    handle = kernel32.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE

    def wait(seconds: float) -> bool:
        if not handle:
            return True  # already gone
        ended = kernel32.WaitForSingleObject(ctypes.c_void_p(handle), int(seconds * 1000)) == 0
        kernel32.CloseHandle(ctypes.c_void_p(handle))
        return ended

    return wait


def not_open(sketches: store.Store, port: int) -> str:
    try:
        sketch_server_on(sketches, port, timeout=1)
    except store.StoreError as problem:
        return f"{store.NAME} is not open. {problem}"
    return f"{store.NAME} is not open."


def close_window(sketches: store.Store, port: int) -> str:
    window = running(sketches, port)
    if not window:
        return not_open(sketches, port)
    ended = wait_for_exit(window["pid"])
    if post(window, "/api/app/close", {}).get("hidden"):
        ended(0)  # lets go of the handle
        return (f"The window of {store.NAME} is closed and its sketch saved. It still runs by the clock; "
                "shutdown ends it.")
    if not ended(20):
        raise store.StoreError(f"{store.NAME} saved but has not closed yet")
    return f"{store.NAME} is closed."


def quit_program(sketches: store.Store, port: int) -> None:
    """Saves and ends the program, also one that would stay by the clock when closed."""
    window = running(sketches, port)
    if not window:
        return
    ended = wait_for_exit(window["pid"])
    post(window, "/api/app/quit", {})
    if not ended(20):
        raise store.StoreError(f"{store.NAME} saved but has not closed yet")


def program_processes() -> dict[int, str]:
    """Other processes of the installed program, which keep its files in use."""
    if not store.FROZEN or os.name != "nt":
        return {}
    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.OpenProcess.restype = ctypes.c_void_p
    ids = (ctypes.c_uint32 * 16384)()
    used = ctypes.c_uint32()
    ctypes.WinDLL("psapi").EnumProcesses(ids, ctypes.sizeof(ids), ctypes.byref(used))
    here = Path(sys.executable).parent
    found = {}
    for pid in ids[:used.value // 4]:
        handle = kernel32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
        if not handle:
            continue
        name = ctypes.create_unicode_buffer(32768)
        size = ctypes.c_uint32(len(name))
        if kernel32.QueryFullProcessImageNameW(ctypes.c_void_p(handle), 0, name, ctypes.byref(size)):
            path = Path(name.value)
            try:
                if (pid != os.getpid() and path.name.lower() in (f"{store.NAME}.exe".lower(), "ai-screenshot-companion-cli.exe")
                        and os.path.samefile(path.parent, here)):
                    found[pid] = f"{path.name} (process {pid})"
            except OSError:
                pass
        kernel32.CloseHandle(ctypes.c_void_p(handle))
    return found


def in_use(sketches: store.Store) -> bool:
    """Whether shutdown would have something to close or end."""
    return bool(any(running(sketches, port) for port in sketches.app_ports())
                or sketches.listeners() or program_processes()
                or any(each["waiting"] for each in sketches.sessions().values()))


def shutdown(sketches: store.Store, seconds: float = 10) -> str:
    """Saves and closes every window, then ends every wait, those of Claude sessions too, so that
    the program's files are free. No hook starts to wait for a while after. Fails if a window cannot
    save, or if something still runs. Never kills anything."""
    for port in sketches.app_ports():
        quit_program(sketches, port)
    deadline = time.monotonic() + seconds
    waits = [(each["pid"], f"a session waiting as '{each['label']}' (process {each['pid']})",
              wait_for_exit(each["pid"]))
             for each in sketches.listeners() if each.get("pid") not in (None, os.getpid())]
    waits += [(each["pid"], f"a Claude session's wait (process {each['pid']})", wait_for_exit(each["pid"]))
              for each in sketches.sessions().values()
              if each["waiting"] and type(each.get("pid")) is int and each["pid"] != os.getpid()]
    sketches.close_to_hooks(True)
    sketches.remove_listeners()
    sketches.remove_sessions()
    left = {pid: name for pid, name, ended in waits if not ended(max(0, deadline - time.monotonic()))}
    while (others := program_processes()) and time.monotonic() < deadline:
        time.sleep(0.2)
    left = {**others, **left}
    if left:
        sketches.close_to_hooks(False)
        raise store.StoreError("Still running: " + ", ".join(left.values()) + ". Close it and try again.")
    return f"{store.NAME} is closed and nothing is waiting."


def status_line(sketches: store.Store, port: int) -> str:
    window = running(sketches, port)
    if not window:
        return not_open(sketches, port)
    if window.get("hidden"):
        return f"{store.NAME} {WAITING}, with no window ({window.get('sketch') or 'new sketch'})."
    return f"{store.NAME} is open ({window.get('sketch') or 'new sketch'})."
