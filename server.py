"""Local web server for AI-Screenshot-Companion. Listens on 127.0.0.1 only. docs/design.md
lists the routes.

Run: python server.py   (port from PORT, default 8766)
"""

import errno
import json
import os
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

sys.dont_write_bytecode = True
import store

PAGE_DIR = Path(__file__).resolve().parent
PAGES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
}
# Oversized bodies are read and thrown away up to this size, so that the client
# receives the error instead of a reset connection.
MAX_DRAIN = 2 * store.MAX_BYTES
CHUNK = 64 * 1024
SHOT_PREFIX = "sketch-shot-"
STALE_SHOT_SECONDS = 3600
# Where the window's own server puts the token its bridge asks for (app.py).
TOKEN_PLACE = b'<meta name="asc-token" content="">'
# What says that there is no IPv6 here, rather than that the port is taken. The numbers are Windows'.
NO_IPV6 = {errno.EAFNOSUPPORT, errno.EADDRNOTAVAIL, 10047, 10049}


def clear_stale_shots(temp: Path) -> None:
    """Render folders left behind by a server or command that was killed."""
    for folder in temp.glob(SHOT_PREFIX + "*"):
        try:
            if time.time() - folder.stat().st_mtime > STALE_SHOT_SECONDS:
                shutil.rmtree(folder, ignore_errors=True)
        except OSError:
            continue


class _Server(ThreadingHTTPServer):
    # On Windows, address reuse would let a second server share the port.
    allow_reuse_address = os.name != "nt"

    def server_bind(self) -> None:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def handle_error(self, request, client_address) -> None:
        pass  # a client that disconnects early is not worth a traceback


class _Ipv6(_Server):
    """A SketchServer's second socket, on [::1]: every request is answered as the first one's."""
    address_family = socket.AF_INET6

    def __init__(self, main: "SketchServer") -> None:
        self.main = main
        super().__init__(("::1", main.server_address[1]), Handler)

    def finish_request(self, request, client_address) -> None:
        Handler(request, client_address, self.main)


class SketchServer(_Server):
    """`both` also listens on [::1], the other address localhost stands for, so that no other program
    can answer the page's address. OSError if that is taken."""
    six = None
    six_serving = False

    def __init__(self, address, sketches: store.Store, app=None, both: bool = False,
                 token: str = "") -> None:
        super().__init__(address, Handler)
        self.token = token
        self.sketches = sketches
        self.app = app  # the desktop window (app.py), on its control server only
        self.jobs: dict[str, dict] = {}
        self.jobs_lock = threading.Lock()
        self.closing = False
        if both:
            try:
                self.six = _Ipv6(self)
            except OSError as problem:
                if not NO_IPV6 & {problem.errno, getattr(problem, "winerror", None)}:
                    self.server_close()
                    raise

    def serve_forever(self, poll_interval: float = 0.5) -> None:
        if self.six:
            self.six_serving = True
            threading.Thread(target=self.six.serve_forever, args=(poll_interval,), daemon=True).start()
        super().serve_forever(poll_interval)

    def shutdown(self) -> None:
        super().shutdown()  # first: once it returns, the second has been started if it will be
        if self.six_serving:
            self.six.shutdown()

    def server_close(self) -> None:
        super().server_close()
        if self.six:
            self.six.server_close()
        if not hasattr(self, "jobs"):
            return  # binding failed
        with self.jobs_lock:
            self.closing = True
        for job in self.jobs.values():
            process = job.get("process")
            if process is not None and process.poll() is None:
                store.kill_tree(process)
                try:
                    process.wait(5)  # its log is open until it ends
                except subprocess.TimeoutExpired:
                    pass
            shutil.rmtree(job["folder"], ignore_errors=True)

    def start_shots(self, names: object, size: object = store.SHOT_SIZES[0]) -> str:
        project, godot = self.sketches.project(), self.sketches.godot()
        names = store.check_screens(names, project)
        size = store.check_size(size)
        if self.sketches.approval_needed(project):
            raise store.not_approved(project)
        with self.jobs_lock:
            if any(job["state"] == "running" for job in self.jobs.values()):
                raise store.StoreError("Screenshots are already being taken", 409)
            for old in self.jobs.values():
                shutil.rmtree(old["folder"], ignore_errors=True)
            self.jobs.clear()
            job_id = secrets.token_hex(8)
            job = {"state": "running", "error": "", "shots": {},
                   "folder": Path(tempfile.mkdtemp(prefix=SHOT_PREFIX))}
            self.jobs[job_id] = job
        threading.Thread(target=self.run_shots, args=(job, names, project, godot, size),
                         daemon=True).start()
        return job_id

    def run_shots(self, job: dict, names: list[str], project: Path, godot: str, size: str) -> None:
        def started(process: subprocess.Popen) -> None:
            with self.jobs_lock:
                job["process"] = process
                if self.closing:
                    store.kill_tree(process)

        try:
            job["shots"] = dict(store.render(names, job["folder"], project, godot, started, size,
                                             approved=self.sketches.approved(project)))
            job["state"] = "done"
        except Exception as exc:
            job["error"] = str(exc)
            job["state"] = "failed"


class Handler(BaseHTTPRequestHandler):
    timeout = 10

    def log_message(self, format: str, *args) -> None:
        pass

    def allowed_hosts(self) -> list[str]:
        port = self.server.server_address[1]
        return [f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"]

    def check_host(self) -> None:
        hosts = self.headers.get_all("Host", [])
        if len(hosts) != 1 or hosts[0].lower() not in self.allowed_hosts():
            raise store.StoreError("Host not allowed", 403)

    def send(self, status: int, content_type: str, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def send_json(self, data: object, status: int = 200) -> None:
        self.send(status, "application/json; charset=utf-8", json.dumps(data).encode("ascii"))

    def send_picture(self, path: Path) -> None:
        self.send(200, store.IMAGE_TYPES[path.suffix[1:]], path.read_bytes())

    def answer(self, route) -> None:
        try:
            route()
        except store.StoreError as exc:
            self.send_json({"error": str(exc)}, exc.status)
        except (ConnectionError, TimeoutError):
            raise
        except Exception:
            traceback.print_exc()
            self.send_json({"error": "Internal error"}, 500)

    def do_GET(self) -> None:
        self.answer(self.get)

    def do_POST(self) -> None:
        self.answer(self.post)

    def do_PUT(self) -> None:
        self.answer(self.put)

    def get(self) -> None:
        self.check_host()
        path = urlsplit(self.path).path
        sketches = self.server.sketches
        match path.strip("/").split("/"):
            case _ if path in PAGES:
                name, content_type = PAGES[path]
                try:
                    body = (PAGE_DIR / name).read_bytes()
                except FileNotFoundError:
                    raise store.StoreError("Not found", 404) from None
                if path == "/" and self.server.token:
                    body = body.replace(TOKEN_PLACE, TOKEN_PLACE[:-2] + self.server.token.encode() + b'">')
                self.send(200, content_type, body)
            case ["api", "screens"]:
                try:
                    project = sketches.project()
                    found = {"screens": store.screen_names(project)}
                    if waiting := sketches.approval_needed(project):
                        found["approval"] = waiting  # shown by the window, which alone can approve
                    self.send_json(found)
                except store.StoreError as problem:
                    self.send_json({"screens": [], "why": str(problem),
                                    "chosen": bool(sketches.settings()["project"])})
            case ["api", "settings"]:
                self.send_settings()
            case ["api", "shots", job_id]:
                job = self.job(job_id)
                state = job["state"]
                images = [{"name": name, "url": f"/api/shots/{job_id}/{name}.png"}
                          for name in job["shots"]] if state == "done" else []
                self.send_json({"state": state, "error": job["error"], "images": images})
            case ["api", "shots", job_id, file]:
                shot = self.job(job_id)["shots"].get(file.removesuffix(".png"))
                if shot is None or not file.endswith(".png"):
                    raise store.StoreError("No such picture", 404)
                self.send_picture(shot)
            case ["api", "sketches"]:
                listed = sketches.summaries()
                for item in listed:
                    del item["unread"]
                self.send_json({"sketches": listed})
            case ["api", "sketches", sketch_id]:
                self.send_json(sketches.load(sketch_id))
            case ["api", "sketches", sketch_id, "images", file]:
                self.send_picture(sketches.image_path(sketch_id, file))
            case ["api", "app"]:
                window = self.server.app
                self.send_json({"app": "ai-screenshot-companion", "pid": os.getpid(), "data": sketches.key,
                                **(window.status() if window else {"window": False})})
            case ["api", "listeners"]:
                self.send_json({"listeners": sketches.listeners()})
            case _:
                raise store.StoreError("Not found", 404)

    def send_settings(self) -> None:
        sketches = self.server.sketches
        settings = sketches.settings()
        problem = None
        try:
            sketches.project()
        except store.StoreError as exc:
            problem = str(exc)
        kind = store.project_kind(settings["project"]) if settings["project"] else None
        self.send_json({**settings, "kind": kind, "found": shutil.which(sketches.godot()),
                        "problem": problem})

    def job(self, job_id: str) -> dict:
        job = self.server.jobs.get(job_id)
        if job is None:
            raise store.StoreError("No such job", 404)
        return job

    def window(self):
        if self.server.app is None:
            raise store.StoreError(f"This server has no {store.NAME} window", 409)
        return self.server.app

    def read_body(self) -> bytes:
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            raise store.StoreError("Content-Length is required") from None
        if length < 0:
            raise store.StoreError("Content-Length is invalid")
        if length > store.MAX_BYTES:
            remaining = min(length, MAX_DRAIN)
            while remaining > 0:
                chunk = self.rfile.read(min(remaining, CHUNK))
                if not chunk:
                    break
                remaining -= len(chunk)
            raise store.StoreError("Request body is too large", 413)
        body = self.rfile.read(length)
        if len(body) != length:
            raise store.StoreError("Request body is incomplete")
        return body

    def checked_body(self, types: tuple[str, ...]) -> bytes:
        # Read first, so that a refused client still receives the answer.
        body = self.read_body()
        self.check_host()
        origin = self.headers.get("Origin")
        if origin is not None and origin.lower() not in [f"http://{h}" for h in self.allowed_hosts()]:
            raise store.StoreError("Origin not allowed", 403)
        if "Content-Type" not in self.headers or self.headers.get_content_type() not in types:
            raise store.StoreError("Content-Type must be " + " or ".join(types))
        return body

    def json_body(self) -> dict:
        def refuse(constant: str):
            raise ValueError(constant)  # NaN and Infinity would break the page

        body = self.checked_body(("application/json",))
        try:
            data = json.loads(body.decode("utf-8"), parse_constant=refuse)
        except (ValueError, RecursionError):
            raise store.StoreError("Body is not valid JSON") from None
        if not isinstance(data, dict):
            raise store.StoreError("Body must be a JSON object")
        return data

    def post(self) -> None:
        sketches = self.server.sketches
        match urlsplit(self.path).path.strip("/").split("/"):
            case ["api", "shots"]:
                body = self.json_body()
                self.send_json({"job": self.server.start_shots(
                    body.get("screens"), body.get("size", store.SHOT_SIZES[0]))})
            case ["api", "app", "open"]:
                sketch_id = self.json_body().get("sketch")
                window = self.window()
                if sketch_id is not None:
                    sketches.load(sketch_id)
                window.open(sketch_id)
                self.send_json({"sketch": sketch_id})
            case ["api", "app", "close"]:
                self.json_body()
                self.window().close()
                self.send_json({"closing": True})
            case ["api", "sketches"]:
                self.send_json(sketches.create(self.json_body().get("title", "")))
            case ["api", "sketches", sketch_id, "images"]:
                data = self.checked_body(tuple(store.IMAGE_TYPES.values()))
                self.send_json({"image": sketches.add_image(sketch_id, data)})
            case ["api", "sketches", sketch_id, "send"]:
                self.send_json(sketches.send(sketch_id, self.json_body()))
            case _:
                self.checked_body(("application/json",))
                raise store.StoreError("Not found", 404)

    def put(self) -> None:
        match urlsplit(self.path).path.strip("/").split("/"):
            case ["api", "settings"]:
                self.server.sketches.set_settings(self.json_body())
                self.send_settings()
            case ["api", "sketches", sketch_id]:
                sketch = self.server.sketches.save(sketch_id, self.json_body())
                self.send_json({"revision": sketch["revision"], "updated": sketch["updated"]})
            case _:
                self.checked_body(("application/json",))
                raise store.StoreError("Not found", 404)


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    try:
        store.move_old_data()
        port = store.port()
        server = SketchServer(("127.0.0.1", port), store.Store(), both=True)
    except store.StoreError as exc:
        print(exc, file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"Cannot use port {port}; is {store.NAME} already running? ({exc})", file=sys.stderr)
        return 1
    clear_stale_shots(Path(tempfile.gettempdir()))
    # Ends like Ctrl+C, so that closing still kills a render and removes its folder.
    signal.signal(signal.SIGTERM, lambda number, frame: sys.exit(128 + number))
    print(f"{store.NAME} at http://127.0.0.1:{server.server_address[1]}/", flush=True)
    with server:
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
