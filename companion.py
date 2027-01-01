"""Commands for your AI, and for the installer. docs/design.md describes them.

Installed: ai-screenshot-companion-cli.exe ...   From source: python companion.py ...
"""

import sys

sys.dont_write_bytecode = True

# Claude Code's hooks run all day in every open session, one of them before every prompt: they load
# only what they need, and no argument may make them print or exit with anything but 0 and 2.
if __name__ == "__main__" and (sys.argv[1:3] == ["--version", "claude-hook"]
                               or sys.argv[1:2] == ["claude-hook"]):
    import prompted

    given = sys.stdin.buffer.read()
    if prompted.nothing_to_do(given):
        sys.exit(0)
    import claude

    sys.exit(claude.hook(given))

import argparse
import secrets
import signal
import time
from pathlib import Path

import claude
import control
import store

TIMED_OUT = 3
SHUT_DOWN = 4


def pictures(wanted: list[tuple[str, str | None]]) -> list[tuple[str, bytes, str | None]]:
    """(page name, picture, note) for each (path, note), in order."""
    found = []
    for path, note in wanted:
        data = Path(path).read_bytes()
        store.image_size(data)  # refuse a bad file before anything is made
        found.append((Path(path).stem, data, note))
    return found


class Picture(argparse.Action):
    """--image and --note fill one list, so each note stays with its picture."""

    def __call__(self, parser, namespace, value, option_string=None) -> None:
        wanted = list(namespace.pictures)
        if self.const == "image":
            wanted.append((value, None))
        elif not wanted or wanted[-1][1] is not None:
            parser.error("--note goes after the --image it belongs to, once")
        elif len(value) > store.NOTE_CHARS:
            parser.error(f"--note may hold at most {store.NOTE_CHARS} characters")
        else:
            wanted[-1] = (wanted[-1][0], value)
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
            for each in [sketch_id] if sketch_id else sketches.sent_ids():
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
        for kind in ("image", "note"):
            command.add_argument(f"--{kind}", action=Picture, const=kind, dest="pictures", default=[])
        command.add_argument("--capture", action="append", default=[], metavar="WHAT",
                             help=f"ask the person to capture something, up to {store.MOST_CAPTURES}")
    command = commands.add_parser("wait")
    command.add_argument("--label", required=True)
    command.add_argument("--sketch")
    command.add_argument("--minutes", type=float, default=240)
    commands.add_parser("open").add_argument("id", nargs="?", metavar="ID or path")
    commands.add_parser("close")
    commands.add_parser("status")
    commands.add_parser("claude-hook", help="for Claude Code's hooks, once connected in the window")
    commands.add_parser("disconnect", help="take the hooks out of Claude Code's settings")
    commands.add_parser("list")
    commands.add_parser("read").add_argument("id")
    commands.add_parser("folder", help="show the data folder")
    command = commands.add_parser("shutdown", help="close the window and end every wait, for an update")
    command.add_argument("--check", action="store_true", help="only say whether there is anything to close")
    command.add_argument("--done", action="store_true", help="the update is over: sessions may join again")
    command = commands.add_parser("remove-data", help="move sketches to the Recycle Bin")
    command.add_argument("--yes", action="store_true")
    return parser.parse_args(argv)


def run(args: argparse.Namespace, sketches: store.Store) -> int:
    if args.command in ("ask", "new"):
        ask = None
        if args.command == "ask":
            ask = {"question": args.question, "choices": args.choice, "answered": False}
        port = store.port()
        shots = pictures(args.pictures)
        # A request for a capture needs no blank page to start from.
        sketch = sketches.create(args.title, ask, None if args.capture and not shots else shots,
                                 args.capture)
        print(f"{sketch['id']}\nhttp://127.0.0.1:{port}/?sketch={sketch['id']}")
    elif args.command == "open":
        sketch_id = args.id
        if sketch_id is not None and not store.ID.fullmatch(sketch_id):
            sketch_id = sketches.open_file(sketch_id)
        print(control.open_window(sketches, store.port(), sketch_id))
    elif args.command == "close":
        print(control.close_window(sketches, store.port()))
    elif args.command == "disconnect":
        print(claude.disconnect(sketches))
    elif args.command == "claude-hook":
        return claude.hook()
    elif args.command == "status":
        print(control.status_line(sketches, store.port()))
    elif args.command == "folder":
        print(f"Data folder: {sketches.root}")
    elif args.command == "shutdown":
        if args.done:
            sketches.close_to_hooks(False)
        elif args.check:
            print("In use" if control.in_use(sketches) else "Not in use")
        else:
            print(control.shutdown(sketches))
    elif args.command == "remove-data":
        if not args.yes:
            raise store.StoreError(f"This moves the sketches in {sketches.root} to the Recycle Bin. "
                                   "Add --yes to do it.")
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
            print(f"{item['id']}  {item['title']}  {item['file']}  "
                  f"(pages {item['pages']}, sends {item['sends']}){marks}")
    else:
        sends = sketches.sends(args.id)  # still there if the file is not
        if not sends:
            sketches.load(args.id)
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
    # Never exit 2 for no arguments: a Claude Code too old for a hook's `args` would run it so.
    if not (sys.argv[1:] if argv is None else argv):
        print("Add --help to see the commands.", file=sys.stderr)
        return 0
    try:
        args = parse(argv)
        sketches = store.Store()
        # Only what reads sketches that are already there. The window converts its own, where it can
        # show how far it is, and an uninstall must always be able to ask.
        if args.command in ("wait", "list", "read"):
            sketches.convert_old()
        return run(args, sketches)
    except (store.StoreError, OSError) as exc:
        print(exc, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
