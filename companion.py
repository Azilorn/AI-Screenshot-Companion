"""Commands for your AI, and for the installer. docs/design.md describes them.

Installed: ai-screenshot-companion-cli.exe ...   From source: python companion.py ...
"""

import argparse
import os
import secrets
import signal
import sys
import tempfile
import time
from pathlib import Path

sys.dont_write_bytecode = True
import control
import store

TIMED_OUT = 3
SHUT_DOWN = 4
# move-data: both data folders exist. Windows' own codes, such as 5 for "access denied" when the
# program cannot start, must not read as this.
OLD_LEFT = 23


def pictures(wanted: list[tuple[str, str, str | None]], sketches: store.Store,
             size: str = store.SHOT_SIZES[0],
             project: str | None = None) -> list[tuple[str, bytes, str | None]]:
    """(page name, picture, note) for each ("screen" or "image", name or path, note), in order."""
    files = {}
    for kind, value, _ in wanted:
        if kind == "image":
            data = Path(value).read_bytes()
            store.image_size(data)  # refuse a bad file before spending time on rendering
            files[value] = (Path(value).stem, data)
    screens = [value for kind, value, _ in wanted if kind == "screen"]
    if screens:
        project = sketches.project(project and os.path.abspath(project))
        with tempfile.TemporaryDirectory(prefix="sketch-shot-", ignore_cleanup_errors=True) as folder:
            shots = {name: (name, path.read_bytes())
                     for name, path in store.render(screens, Path(folder), project, sketches.godot(),
                                                    size=size, approved=sketches.approved(project))}
    return [(*(shots if kind == "screen" else files)[value], note) for kind, value, note in wanted]


class Picture(argparse.Action):
    """--screen, --image and --note fill one list, so the order given is kept."""

    def __call__(self, parser, namespace, value, option_string=None) -> None:
        wanted = list(namespace.pictures)
        if self.const != "note":
            wanted.append((self.const, value, None))
        elif not wanted or wanted[-1][2] is not None:
            parser.error("--note goes after the --screen or --image it belongs to, once")
        elif len(value) > store.NOTE_CHARS:
            parser.error(f"--note may hold at most {store.NOTE_CHARS} characters")
        else:
            wanted[-1] = (*wanted[-1][:2], value)
        namespace.pictures = wanted


def wait(sketches: store.Store, label: str, sketch_id: str | None, minutes: float,
         listener_id: str | None = None, out=None) -> int:
    """Listens until a sketch is sent to this listener, then prints its brief."""
    out = out or sys.stdout
    if sketch_id is not None:
        sketches.load(sketch_id)
    listener_id = listener_id or "w-" + secrets.token_hex(6)
    deadline = time.monotonic() + minutes * 60
    try:
        sketches.touch_listener(listener_id, label, sketch_id)
        while True:
            found = []
            for each in [sketch_id] if sketch_id else sketches.ids():
                found += [folder for _, folder, send in sketches.sends(each)
                          if send["listener"] == listener_id and not sketches.is_read(folder)]
            if found:
                for folder in found:
                    print(sketches.brief(folder), file=out, flush=True)
                    sketches.mark_read(folder)
                return 0
            if not sketches.keep_listener(listener_id):
                print(f"{store.NAME} was closed for an update", file=out, flush=True)
                return SHUT_DOWN
            left = deadline - time.monotonic()
            if left <= 0:
                print(f"Nothing was sent in {minutes:g} minutes.", file=out, flush=True)
                return TIMED_OUT
            time.sleep(min(1.0, left))
    finally:
        sketches.remove_listener(listener_id)


def parse(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="ai-screenshot-companion-cli" if store.FROZEN else store.COMMAND,
                                     description=f"{store.NAME} commands for your AI.")
    parser.add_argument("--version", action="version", version=store.VERSION)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("ask", "new"):
        command = commands.add_parser(name)
        command.add_argument("--title", required=True)
        if name == "ask":
            command.add_argument("--question", required=True)
            command.add_argument("--choice", action="append", default=[])
        for kind in ("screen", "image", "note"):
            command.add_argument(f"--{kind}", action=Picture, const=kind, dest="pictures", default=[])
        command.add_argument("--size", choices=store.SHOT_SIZES, default=store.SHOT_SIZES[0])
        command.add_argument("--project", help="draw screens from this project folder, this once")
        command.add_argument("--capture", action="append", default=[], metavar="WHAT",
                             help=f"ask the person to capture something, up to {store.MOST_CAPTURES}")
    command = commands.add_parser("wait")
    command.add_argument("--label", required=True)
    command.add_argument("--sketch")
    command.add_argument("--minutes", type=float, default=240)
    commands.add_parser("open").add_argument("id", nargs="?")
    commands.add_parser("close")
    commands.add_parser("status")
    commands.add_parser("list")
    commands.add_parser("read").add_argument("id")
    command = commands.add_parser("settings")
    for key in store.SETTINGS:
        command.add_argument(f"--{key}", metavar="PATH", help=f"--{key}= clears it")
    command = commands.add_parser("shutdown", help="close the window and end every wait, for an update")
    command.add_argument("--check", action="store_true", help="only say whether there is anything to close")
    commands.add_parser("move-data", help="rename the data folder Sketch used, if it is still there")
    command = commands.add_parser("remove-data", help="move sketches and settings to the Recycle Bin")
    command.add_argument("--yes", action="store_true")
    return parser.parse_args(argv)


def run(args: argparse.Namespace, sketches: store.Store) -> int:
    if args.command in ("ask", "new"):
        ask = None
        if args.command == "ask":
            ask = {"question": args.question, "choices": args.choice, "answered": False}
        port = store.port()
        if len(args.capture) > store.MOST_CAPTURES:  # before spending time on rendering
            raise store.StoreError(f"Ask for at most {store.MOST_CAPTURES} captures")
        shots = pictures(args.pictures, sketches, args.size, args.project)
        # A request for a capture needs no blank page to start from.
        sketch = sketches.create(args.title, ask, None if args.capture and not shots else shots,
                                 args.capture)
        print(f"{sketch['id']}\nhttp://127.0.0.1:{port}/?sketch={sketch['id']}")
    elif args.command == "open":
        print(control.open_window(sketches, store.port(), args.id))
    elif args.command == "close":
        print(control.close_window(sketches, store.port()))
    elif args.command == "status":
        print(control.status_line(sketches, store.port()))
    elif args.command == "settings":
        changes = {key: value and os.path.abspath(value.strip('"'))
                   for key in store.SETTINGS if (value := getattr(args, key)) is not None}
        settings = sketches.set_settings(changes) if changes else sketches.settings()
        print(f"Data folder: {sketches.root}")
        project = settings["project"]
        kind = store.project_kind(project) if project else None
        how = {"file": f" (screens from its {store.SCREENS_FILE})", "godot": " (Godot)"}.get(kind, "")
        print(f"Project folder: {project or '(none)'}{how}")
        if kind == "file":
            try:
                if sketches.approval_needed(Path(project)):
                    print("Its command is not approved yet: approve it in the window.")
            except store.StoreError as problem:
                print(problem)
        else:
            print(f"Godot program: {settings['godot'] or '(not set, using ' + sketches.godot() + ')'}")
        if left := store.move_old_data(0):
            print(f"Old data folder, left alone and not used: {left}")
    elif args.command == "move-data":
        if stranded := store.stranded_data():
            raise store.StoreError(
                f"Your sketches were not moved. They are still here, where SKETCH_HOME points:\n"
                f"{stranded}\n\n{store.NAME} reads ASC_HOME instead. Set the environment variable "
                f"ASC_HOME to that same folder.")
        if left := store.move_old_data(store.LOCK_WAIT):
            print(f"Both folders exist, so nothing was moved or merged. {store.NAME} uses "
                  f"{sketches.root}. Your older sketches are still in {left}")
            return OLD_LEFT
    elif args.command == "shutdown":
        if args.check:
            print("In use" if control.in_use(sketches) else "Not in use")
        else:
            print(control.shutdown(sketches))
    elif args.command == "remove-data":
        if not args.yes:
            raise store.StoreError(f"This moves the sketches and settings in {sketches.root} to the "
                                   "Recycle Bin. Add --yes to do it.")
        if any(control.running(sketches, port) for port in sketches.app_ports()):
            raise store.StoreError(f"{store.NAME} is open. Run {store.COMMAND} shutdown first.")
        moved, left = sketches.remove_data()
        print(f"Moved to the Recycle Bin: {', '.join(moved) or 'nothing'}")
        if left:
            print(f"Left in {sketches.root}, as {store.NAME} did not make them: {', '.join(left)}")
    elif args.command == "wait":
        return wait(sketches, args.label, args.sketch, args.minutes)
    elif args.command == "list":
        for item in sketches.summaries():
            marks = ("  UNREAD" if item["unread"] else "") + ("  asking" if item["asking"] else "")
            print(f"{item['id']}  {item['title']}  (pages {item['pages']}, sends {item['sends']}){marks}")
    else:
        sketches.load(args.id)
        sends = sketches.sends(args.id)
        if not sends:
            raise store.StoreError("Nothing has been sent from that sketch yet")
        folder = sends[-1][1]
        print(sketches.brief(folder), flush=True)
        sketches.mark_read(folder)
    return 0


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    # A stopped background task must still remove its listener file.
    signal.signal(signal.SIGTERM, lambda number, frame: sys.exit(128 + number))
    try:
        args = parse(argv)
        # Not before shutting down or removing, which an uninstall must always be able to do.
        if args.command not in ("shutdown", "remove-data", "move-data"):
            store.move_old_data()
        return run(args, store.Store())
    except (store.StoreError, OSError) as exc:
        print(exc, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
