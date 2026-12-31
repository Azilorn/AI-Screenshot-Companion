"""Tests for AI-Screenshot-Companion, in temporary folders. Godot is never started, no window is
shown and nothing of the screen is captured.

python test_companion.py
"""

import contextlib
import ctypes
import http.client
import io
import json
import os
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock
import zlib
from pathlib import Path

sys.dont_write_bytecode = True
import app
import capture
import companion
import control
import server
import store

PNG = b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">II", 640, 360) + bytes(9)


def send_body(image: str, listener: str | None = None) -> dict:
    return {"target": "this" if listener else "new", "listener": listener, "choice": "Left",
            "notes": "Move it up \u2191", "pages": [
                {"name": "../shop", "drawn": image, "original": image, "layers": ["Drawing"]}]}


def make_project(folder: Path, screens: str = '"menu", "shop"') -> Path:
    (folder / "tools").mkdir(parents=True)
    (folder / "project.godot").write_text("")
    (folder / "tools" / "screenshots.gd").write_text(f"const SCREENS: Array[String] = [{screens}]")
    return folder


class Base(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name).resolve()
        # Store() with no folder, and anything that asks for it, stays in here too.
        environment = unittest.mock.patch.dict(os.environ, ASC_HOME=str(self.folder / "home"))
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop("SKETCH_HOME", None)  # put back by the patch
        self.sketches = store.Store()
        self.sketches.root.mkdir()

    def set_project(self) -> Path:
        project = make_project(self.folder / "game")
        self.sketches.set_settings({"project": str(project)})
        return project

    def new_sketch(self, ask: dict | None = None) -> tuple[str, str]:
        made = self.sketches.create("Shop", ask, [("shop", PNG)])
        return made["id"], made["pages"][0]["layers"][0]["image"]


class StoreTest(Base):
    def test_round_trip(self) -> None:
        sketch_id, image = self.new_sketch()
        made = self.sketches.load(sketch_id)
        page = made["pages"][0]
        self.assertEqual((page["width"], page["height"]), (640, 360))
        self.assertEqual([x["name"] for x in page["layers"]], ["Screenshot", "Drawing"])
        self.assertEqual(self.sketches.image_path(sketch_id, image).read_bytes(), PNG)
        made["notes"] = "hello"
        self.sketches.save(sketch_id, made)
        saved = self.sketches.load(sketch_id)
        self.assertEqual((saved["notes"], saved["revision"]), ("hello", 2))
        self.assertEqual(self.sketches.summaries()[0]["pages"], 1)

    def test_bad_ids_and_image_names(self) -> None:
        sketch_id, _ = self.new_sketch()
        for bad in ("..", "a/b", "A", "", "a" * 41, "ab\n", None):
            with self.assertRaises(store.StoreError):
                self.sketches.load(bad)
        for bad in ("../sketch.json", "0123456789abcdef.gif", "0123456789ABCDEF.png", None):
            with self.assertRaises(store.StoreError):
                self.sketches.image_path(sketch_id, bad)
        with self.assertRaises(store.StoreError):
            self.sketches.add_image(sketch_id, b"not a picture")
        made = self.sketches.load(sketch_id)
        made["pages"][0]["layers"][0]["image"] = "../../x.png"
        with self.assertRaises(store.StoreError):
            self.sketches.save(sketch_id, made)

    def test_stale_revision(self) -> None:
        sketch_id, _ = self.new_sketch()
        made = self.sketches.load(sketch_id)
        self.sketches.save(sketch_id, made)
        with self.assertRaises(store.StoreError) as caught:
            self.sketches.save(sketch_id, made)
        self.assertEqual(caught.exception.status, 409)

    def test_jpeg_and_webp_sizes(self) -> None:
        jpeg = b"\xff\xd8\xff\xe0\x00\x04ab\xff\xc0\x00\x11\x08" + struct.pack(">HH", 20, 30) + bytes(12)
        webp = b"RIFF\0\0\0\0WEBPVP8X" + bytes(8) + (29).to_bytes(3, "little") + (19).to_bytes(3, "little")
        self.assertEqual(store.image_size(jpeg), (30, 20))
        self.assertEqual(store.image_size(webp), (30, 20))

    def test_screens_are_read_and_checked(self) -> None:
        project = self.set_project()
        self.assertEqual(store.screen_names(project), ["menu", "shop"])
        with self.assertRaises(store.StoreError):
            store.check_screens(["shop", "--headless"], project)

    def test_unread_and_read(self) -> None:
        sketch_id, image = self.new_sketch({"question": "Where?", "choices": ["Left"], "answered": False})
        answer = self.sketches.send(sketch_id, send_body(image))
        self.assertEqual((answer["send"], answer["delivered"], answer["revision"]), (1, False, 2))
        self.assertTrue(self.sketches.load(sketch_id)["ask"]["answered"])
        folder = self.sketches.sends(sketch_id)[0][1]
        brief = (folder / "brief.md").read_text(encoding="utf-8")
        self.assertIn("Where?", brief)
        self.assertIn(str(folder / "shop-drawn.png"), brief)
        self.assertIn(str(folder / "brief.md"), answer["paste"])
        self.assertTrue(self.sketches.summaries()[0]["unread"])
        with contextlib.redirect_stdout(io.StringIO()) as printed:
            self.assertEqual(companion.run(companion.parse(["read", sketch_id]), self.sketches), 0)
        self.assertIn("Move it up \u2191", printed.getvalue())
        self.assertFalse(self.sketches.summaries()[0]["unread"])

    def test_answered_now_only_when_the_send_raised_the_revision(self) -> None:
        sketch_id, image = self.new_sketch({"question": "Where?", "choices": [], "answered": False})
        first = self.sketches.send(sketch_id, send_body(image))
        self.assertEqual((first["answered_now"], first["revision"]), (True, 2))
        self.sketches.save(sketch_id, self.sketches.load(sketch_id))  # another tab
        second = self.sketches.send(sketch_id, send_body(image))
        self.assertEqual((second["answered_now"], second["revision"]), (False, 3))

    def test_listener_that_never_reads_is_not_delivered(self) -> None:
        sketch_id, image = self.new_sketch()
        self.sketches.touch_listener("w-dead", "x", None)  # still looks live
        with unittest.mock.patch.object(store, "READ_SECONDS", 0.2):
            self.assertFalse(self.sketches.send(sketch_id, send_body(image, "w-dead"))["delivered"])
        self.assertTrue(self.sketches.summaries()[0]["unread"])

    def test_unmarked_page_lists_only_its_original(self) -> None:
        sketch_id, image = self.new_sketch()
        body = send_body(image)
        body["pages"] = [
            {"name": "shop", "marked": False, "drawn": None, "original": image, "layers": []},
            {"name": "blank", "marked": False, "drawn": image, "original": None, "layers": []}]
        self.sketches.send(sketch_id, body)
        _, folder, sent = self.sketches.sends(sketch_id)[0]
        brief = (folder / "brief.md").read_text(encoding="utf-8")
        self.assertEqual(brief.count("No drawing on this page"), 2)
        self.assertIn(str(folder / "shop-original.png"), brief)
        self.assertIn(str(folder / "blank-drawn.png"), brief)
        self.assertNotIn("shop-drawn", brief)
        self.assertNotIn("drawn", sent["pages"][0])
        self.assertFalse((folder / "shop-drawn.png").exists())

    def test_delivery_to_the_named_listener_only(self) -> None:
        sketch_id, image = self.new_sketch()
        outputs = {"w-one": io.StringIO(), "w-two": io.StringIO()}
        codes = {}

        def listen(name: str) -> None:
            codes[name] = companion.wait(self.sketches, name, None, 0.05, name, outputs[name])

        threads = [threading.Thread(target=listen, args=(name,)) for name in outputs]
        for thread in threads:
            thread.start()
        while len(self.sketches.listeners()) < 2:
            time.sleep(0.02)
        self.assertTrue(self.sketches.send(sketch_id, send_body(image, "w-two"))["delivered"])
        for thread in threads:
            thread.join(10)
        self.assertEqual(codes, {"w-one": companion.TIMED_OUT, "w-two": 0})
        self.assertIn("# Shop", outputs["w-two"].getvalue())
        self.assertNotIn("# Shop", outputs["w-one"].getvalue())
        self.assertEqual(self.sketches.listeners(), [])
        self.assertFalse(self.sketches.summaries()[0]["unread"])

    def test_listener_bound_to_another_sketch_is_refused(self) -> None:
        first, image = self.new_sketch()
        second, _ = self.new_sketch()
        self.sketches.touch_listener("w-bound", "x", second)
        with self.assertRaises(store.StoreError):
            self.sketches.send(first, send_body(image, "w-bound"))
        self.assertEqual(self.sketches.sends(first), [])


def page_body(image: str, name: str = "shop", note: str = "", **more) -> dict:
    return {"name": name, "note": note, "drawn": image, "original": image, "layers": ["Drawing"], **more}


class ReviewTest(Base):
    def brief(self, sketch_id: str, **body) -> str:
        self.sketches.send(sketch_id, {**send_body("x"), **body})
        return (self.sketches.sends(sketch_id)[-1][1] / "brief.md").read_text(encoding="utf-8")

    def test_notes_and_ticks_round_trip_and_old_sketches(self) -> None:
        sketch_id, _ = self.new_sketch()
        made = self.sketches.load(sketch_id)
        self.assertNotIn("note", made["pages"][0])  # an old sketch has none of the fields
        self.sketches.save(sketch_id, made)
        made = self.sketches.load(sketch_id)
        made["pages"][0].update(note="bigger\nplease", tick=False, sent={"send": 2, "print": "abc"})
        self.sketches.save(sketch_id, made)
        saved = self.sketches.load(sketch_id)["pages"][0]
        self.assertEqual((saved["note"], saved["tick"], saved["sent"]),
                         ("bigger\nplease", False, {"send": 2, "print": "abc"}))
        for bad in ({"note": "x" * 20001}, {"note": None}, {"tick": 1}, {"sent": {"send": "2", "print": "a"}}):
            made = self.sketches.load(sketch_id)
            made["pages"][0].update(bad)
            with self.assertRaises(store.StoreError):
                self.sketches.save(sketch_id, made)

    def test_brief_for_one_and_several_pages(self) -> None:
        made = self.sketches.create("Two\n## lines", None, [("shop", PNG, "start here"), ("menu", PNG)])
        sketch_id, first = made["id"], made["pages"][0]
        image = first["layers"][0]["image"]
        self.assertEqual(first["note"], "start here")
        self.assertNotIn("note", made["pages"][1])
        one = self.brief(sketch_id, pages=[page_body(image, note="a\nb", id="p1")])
        self.assertIn("# Two ## lines\n", one)
        self.assertIn("## 1 of 1: shop\nNote:\n> a\n> b\nDrawn: ", one)
        self.assertIn("Not sent: menu", one)
        self.assertIn("## Overall note\n> Move it up", one)
        both = self.brief(sketch_id, notes="", pages=[page_body(image, id="p1"), page_body(image, "menu", id="p2")])
        self.assertIn("## 1 of 2: shop\nNo note\n", both)
        self.assertIn("## 2 of 2: menu\n", both)
        self.assertNotIn("Not sent", both)
        self.assertLess(both.index("Original: "), both.index("Layers: "))

    def test_user_text_cannot_pose_as_the_brief(self) -> None:
        sketch_id, image = self.new_sketch()
        fake = "hi\n## 2 of 2: fake\r## Overall note\u2028## x"
        brief = self.brief(sketch_id, notes=fake, choice="a\n## b",
                           pages=[page_body(image, "n\n## c", fake)])
        headings = [line for line in brief.splitlines() if line.startswith("##")]
        self.assertEqual(headings, ["## 1 of 1: n ## c", "## Overall note"])
        self.assertIn("> ## 2 of 2: fake", brief)
        self.assertIn("Choice: a ## b", brief)

    def test_same_named_pages_stay_apart(self) -> None:
        made = self.sketches.create("Shop", None, [("shop", PNG), ("shop", PNG), ("shop", PNG)])
        image = made["pages"][0]["layers"][0]["image"]
        brief = self.brief(made["id"], pages=[page_body(image, id="p1"), page_body(image, id="p3")])
        self.assertIn("## 1 of 2: shop (number 1 in the strip)", brief)
        self.assertIn("## 2 of 2: shop (number 3 in the strip)", brief)
        self.assertIn("Not sent: shop (number 2 in the strip)", brief)
        self.assertIn("shop-2-drawn.png", brief)

    def test_empty_pages_need_a_question(self) -> None:
        sketch_id, _ = self.new_sketch()
        with self.assertRaises(store.StoreError):
            self.sketches.send(sketch_id, {**send_body("x"), "pages": []})
        self.assertEqual(self.sketches.sends(sketch_id), [])
        sketch_id, _ = self.new_sketch({"question": "Where?\n## no", "choices": ["Left"], "answered": False})
        brief = self.brief(sketch_id, pages=[])
        self.assertIn("## Question\n> Where? ## no\n", brief)
        self.assertIn("Choice: Left", brief)
        self.assertIn("Not sent: shop", brief)
        self.assertTrue(self.sketches.load(sketch_id)["ask"]["answered"])


    def test_pins_are_listed_after_the_note(self) -> None:
        sketch_id, image = self.new_sketch()
        body = send_body(image)
        body["pages"][0].update(note="see pins", pins=[
            {"number": 1, "x": 100, "y": 80, "x2": 300, "y2": 200}, {"number": 2, "x": 640, "y": 90}])
        self.sketches.send(sketch_id, body)
        folder = self.sketches.root / "sketches" / sketch_id / "sent" / "1"
        self.assertIn("Note:\n> see pins\nPicture size: 640x360\nPins:\n"
                      "- 1: points to (300, 200), number at (100, 80)\n- 2: at (640, 90)\nDrawn: ",
                      (folder / "brief.md").read_text(encoding="utf-8"))
        for without in (send_body(image), body):
            without["pages"][0]["pins"] = []
            number = self.sketches.send(sketch_id, without)["send"]
            brief = (folder.parent / str(number) / "brief.md").read_text(encoding="utf-8")
            self.assertNotIn("Pin", brief)
            self.assertNotIn("Picture size", brief)

    def test_pin_limits(self) -> None:
        sketch_id, image = self.new_sketch()
        pin = {"number": 1, "x": 1, "y": 2}
        body = send_body(image)
        body["pages"][0]["pins"] = [pin] * 200
        self.sketches.send(sketch_id, body)
        for bad in (None, "x", [1], [pin] * 201, [{"number": 1, "x": 1}], [{**pin, "x2": 3}],
                    [{**pin, "x": 1.5}], [{**pin, "y": True}], [{**pin, "number": "1"}],
                    [{**pin, "x": 100001}], [{**pin, "more": 1}]):
            body["pages"][0]["pins"] = bad
            with self.assertRaises(store.StoreError, msg=repr(bad)[:60]):
                self.sketches.send(sketch_id, body)
        self.assertEqual(len(self.sketches.sends(sketch_id)), 1)


class CommandTest(Base):
    def test_notes_follow_their_picture_in_the_order_given(self) -> None:
        for name in ("a", "b"):
            (self.sketches.root / f"{name}.png").write_bytes(PNG)
        a, b = str(self.sketches.root / "a.png"), str(self.sketches.root / "b.png")
        args = companion.parse(["new", "--title", "x", "--image", b, "--screen", "shop", "--note", "two",
                             "--image", a, "--note", "three"])

        self.set_project()

        def render(names, folder, project, godot, started=None, size="1280x720", approved=None):
            (folder / "shop.png").write_bytes(PNG)
            return [("shop", folder / "shop.png")]

        with unittest.mock.patch.object(store, "render", render), contextlib.redirect_stdout(io.StringIO()):
            companion.run(args, self.sketches)
        pages = self.sketches.load(self.sketches.ids()[0])["pages"]
        self.assertEqual([(p["name"], p.get("note")) for p in pages], [("b", None), ("shop", "two"), ("a", "three")])
        for bad in (["--note", "first"], ["--image", a, "--note", "1", "--note", "2"]):
            with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                companion.parse(["new", "--title", "x", *bad])


class SizeAndProjectTest(Base):
    def test_sizes_are_checked_and_passed_to_godot(self) -> None:
        self.assertEqual(companion.parse(["new", "--title", "x"]).size, "1280x720")
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            companion.parse(["new", "--title", "x", "--size", "100x100"])
        with self.assertRaises(store.StoreError):
            store.check_size(["1280x720"])
        commands = []
        project = self.set_project()

        def popen(command, **options):
            commands.append(command)
            raise OSError("not started")

        with unittest.mock.patch.object(store.subprocess, "Popen", popen):
            for size in ("1280x720", "3840x2160"):
                with self.assertRaises(store.StoreError):
                    store.render(["shop"], self.sketches.root, project, "godot", size=size)
        self.assertNotIn("--window", commands[0])
        self.assertEqual(commands[1][-3:], ["--window", "3840x2160", "shop"])

    def test_window_stays_on_a_screen(self) -> None:
        screens = [(0, 0, 2000, 1000)]
        first = app.fit_geometry(None, screens)
        self.assertEqual((first["x"], first["y"], first["width"], first["height"]), (200, 100, 1600, 800))
        saved = {"x": 50, "y": 60, "width": 800, "height": 600, "maximized": True}
        self.assertEqual(app.fit_geometry(saved, screens), saved)
        gone = app.fit_geometry({**saved, "x": 4000}, screens)
        self.assertEqual((gone["x"], gone["y"], gone["width"]), (600, 200, 800))
        self.assertEqual(app.fit_geometry({"x": "?"}, screens)["width"], 1600)

    def test_log_is_kept_small(self) -> None:
        for _ in range(30):
            self.sketches.log("x" * 10000)
        self.assertLessEqual((self.sketches.root / "app.log").stat().st_size, store.LOG_BYTES)


class FakeWindow:
    def __init__(self) -> None:
        self.opened, self.closed, self.fails = [], False, False

    def status(self) -> dict:
        return {"window": True, "ready": True, "sketch": self.opened[-1] if self.opened else None}

    def open(self, sketch_id: str | None) -> None:
        self.opened.append(sketch_id)

    def close(self) -> None:
        if self.fails:
            raise store.StoreError("Not saved", 409)
        self.closed = True


class WindowRoutesTest(Base):
    def serve(self, window=None) -> server.SketchServer:
        made = server.SketchServer(("127.0.0.1", 0), self.sketches, app=window)
        threading.Thread(target=made.serve_forever, args=(0.05,), daemon=True).start()
        self.addCleanup(made.server_close)
        self.addCleanup(made.shutdown)
        return made

    def test_open_status_and_close(self) -> None:
        window = FakeWindow()
        port = self.serve(window).server_address[1]
        self.assertIsNone(control.running(self.sketches, 1))
        self.assertEqual(control.status_line(self.sketches, 1), f"{store.NAME} is not open.")
        self.sketches.set_app_state(1, {"pid": os.getpid(), "control": port})
        sketch_id, _ = self.new_sketch()
        self.assertIn(sketch_id, control.open_window(self.sketches, 1, sketch_id))
        self.assertEqual(window.opened, [sketch_id])
        with self.assertRaises(store.StoreError):
            control.open_window(self.sketches, 1, "no-such-sketch")
        window.fails = True
        with self.assertRaisesRegex(store.StoreError, "Not saved"):
            control.post(control.running(self.sketches, 1), "/api/app/close", {})
        self.assertFalse(window.closed)
        window.fails = False
        control.post(control.running(self.sketches, 1), "/api/app/close", {})
        self.assertTrue(window.closed)
        # A state file left behind, naming a port that another program now holds.
        self.sketches.set_app_state(1, {"pid": os.getpid() + 1, "control": port})
        self.assertIsNone(control.running(self.sketches, 1))

    def test_routes_are_checked_and_need_a_window(self) -> None:
        window = FakeWindow()
        for app_window, expected in ((window, 403), (None, 409)):
            port = self.serve(app_window).server_address[1]
            connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            self.addCleanup(connection.close)
            headers = {"Content-Type": "application/json"}
            if app_window:
                headers["Origin"] = "http://evil.example"
            connection.request("POST", "/api/app/close", b"{}", headers)
            self.assertEqual(connection.getresponse().status, expected)
        self.assertFalse(window.closed)

    def test_open_without_a_build_says_so(self) -> None:
        with unittest.mock.patch.object(store, "SOURCE", self.folder):
            with self.assertRaisesRegex(store.StoreError, "build.py"):
                control.open_window(self.sketches, 1, None)


class ServerTest(Base):
    def setUp(self) -> None:
        super().setUp()
        self.server = server.SketchServer(("127.0.0.1", 0), self.sketches)
        threading.Thread(target=self.server.serve_forever, args=(0.05,), daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.host = f"127.0.0.1:{self.server.server_address[1]}"

    def request(self, method: str, path: str, body: bytes | None = None, **headers: str):
        connection = http.client.HTTPConnection(*self.server.server_address, timeout=5)
        self.addCleanup(connection.close)
        sent = {"Host": self.host}
        if body is not None:
            sent["Content-Type"] = "application/json"
        sent.update({name.replace("_", "-"): value for name, value in headers.items()})
        connection.request(method, path, body, sent)
        answer = connection.getresponse()
        return answer.status, answer.read(), answer

    def test_host_origin_and_type_refusal(self) -> None:
        body = json.dumps({"title": "x"}).encode()
        self.assertEqual(self.request("GET", "/api/sketches", Host="evil.example")[0], 403)
        self.assertEqual(self.request("POST", "/api/sketches", body, Host="evil.example")[0], 403)
        self.assertEqual(self.request("POST", "/api/sketches", body, Origin="http://evil.example")[0], 403)
        self.assertEqual(self.request("POST", "/api/sketches", body, Content_Type="text/plain")[0], 400)
        self.assertEqual(self.sketches.ids(), [])
        self.assertEqual(self.request("POST", "/api/sketches", body, Origin=f"http://{self.host}")[0], 200)

    def test_routes(self) -> None:
        status, data, answer = self.request("POST", "/api/sketches", b'{"title": "x"}')
        self.assertEqual(answer.headers["Cache-Control"], "no-store")
        self.assertEqual(answer.headers["X-Content-Type-Options"], "nosniff")
        made = json.loads(data)
        url = f"/api/sketches/{made['id']}"
        status, data, _ = self.request("POST", url + "/images", PNG, Content_Type="image/png")
        image = json.loads(data)["image"]
        self.assertEqual(self.request("GET", f"{url}/images/{image}")[1], PNG)
        body = json.dumps(made).encode()
        self.assertEqual(self.request("PUT", url, body)[0], 200)
        self.assertEqual(self.request("PUT", url, body)[0], 409)
        status, data, _ = self.request("POST", url + "/send", json.dumps(send_body(image)).encode())
        self.assertEqual((status, json.loads(data)["send"]), (200, 1))
        listed = json.loads(self.request("GET", "/api/sketches")[1])["sketches"]
        self.assertEqual(listed[0]["sends"], 1)
        self.assertEqual(self.request("GET", "/api/sketches/..")[0], 400)
        self.assertEqual(self.request("GET", url + "/images/..")[0], 400)
        self.set_project()
        self.assertEqual(self.request("POST", "/api/shots", b'{"screens": ["nope"]}')[0], 400)

    def test_settings_routes(self) -> None:
        def get(path: str) -> dict:
            return json.loads(self.request("GET", path)[1])

        self.assertEqual(get("/api/screens")["screens"], [])
        self.assertIn("settings --project", get("/api/screens")["why"])
        self.assertEqual(self.request("POST", "/api/shots", b'{"screens": ["shop"]}')[0], 409)
        project = make_project(self.folder / "game")
        body = json.dumps({"project": str(project)}).encode()
        self.assertEqual(self.request("GET", "/api/settings", Host="evil.example")[0], 403)
        self.assertEqual(self.request("PUT", "/api/settings", body, Host="evil.example")[0], 403)
        self.assertEqual(self.request("PUT", "/api/settings", body, Origin="http://evil.example")[0], 403)
        self.assertEqual(self.request("PUT", "/api/settings", body, Content_Type="text/plain")[0], 400)
        self.assertIsNone(get("/api/settings")["project"])
        status, data, _ = self.request("PUT", "/api/settings", body)
        self.assertEqual((status, json.loads(data)["project"], json.loads(data)["problem"]),
                         (200, str(project), None))
        self.assertEqual(get("/api/screens"), {"screens": ["menu", "shop"]})
        (project / "project.godot").unlink()
        self.assertIn("project.godot", get("/api/settings")["problem"])
        self.assertIn("project.godot", get("/api/screens")["why"])


def run_command(sketches: store.Store, *argv: str) -> str:
    with contextlib.redirect_stdout(io.StringIO()) as printed:
        companion.run(companion.parse(list(argv)), sketches)
    return printed.getvalue()


class SettingsTest(Base):
    def test_no_project(self) -> None:
        self.assertEqual(self.sketches.settings(), {"project": None, "godot": None})
        with self.assertRaisesRegex(store.StoreError, "settings --project"):
            run_command(self.sketches, "new", "--title", "x", "--screen", "shop")
        run_command(self.sketches, "new", "--title", "x")  # a blank page needs none
        self.assertEqual(len(self.sketches.ids()), 1)

    def test_set_show_clear_and_refuse(self) -> None:
        project = make_project(self.folder / "game")
        program = self.folder / "godot.exe"
        program.write_bytes(b"")
        printed = run_command(self.sketches, "settings", "--project", str(project), "--godot", str(program))
        self.assertIn(f"Data folder: {self.sketches.root}", printed)
        self.assertEqual(self.sketches.settings(), {"project": str(project), "godot": str(program)})
        self.assertEqual(self.sketches.godot(), str(program))
        bad = make_project(self.folder / "bare")
        (bad / "tools" / "screenshots.gd").write_text("")
        for changes in ({"project": str(self.folder)}, {"project": str(bad)}, {"project": "game"},
                        {"project": 1}, {"godot": str(self.folder / "none.exe")}, {"other": None},
                        {"project": None, "godot": str(project / "project.godot")}):
            with self.assertRaises(store.StoreError):
                self.sketches.set_settings(changes)
        self.assertEqual(self.sketches.settings()["project"], str(project))
        run_command(self.sketches, "settings", "--project=", "--godot=")
        self.assertEqual(self.sketches.settings(), {"project": None, "godot": None})
        with unittest.mock.patch.dict(os.environ, GODOT="from-the-variable"):
            self.assertEqual(self.sketches.godot(), "from-the-variable")

    def test_project_for_one_command(self) -> None:
        project = make_project(self.folder / "game")
        used = []

        def render(names, folder, project, godot, started=None, size="1280x720", approved=None):
            used.append(project)
            (folder / "shop.png").write_bytes(PNG)
            return [("shop", folder / "shop.png")]

        with unittest.mock.patch.object(store, "render", render):
            run_command(self.sketches, "new", "--title", "x", "--screen", "shop", "--project", str(project))
        self.assertEqual(used, [project])
        self.assertIsNone(self.sketches.settings()["project"])


# Writes the PNG it is asked for, and notes how it was called.
SHOT_SCRIPT = """import json, os, sys, time
name, out = sys.argv[1], sys.argv[2]
with open("calls.txt", "a") as calls:
    calls.write(json.dumps([sys.argv[1:], os.getcwd()]) + "\\n")
if name == "fails":
    print("it broke here"); sys.exit(3)
if name == "slow":
    time.sleep(30)
if name != "nothing":
    data = open("shot.png", "rb").read()
    open(out, "wb").write(b"not a picture" if name == "junk" else data)
"""


def real_png(width: int = 4, height: int = 3) -> bytes:
    return capture.png((width, height, bytes(width * height * 4)))


class FileProjectBase(Base):
    def file_project(self, screens=("home", "settings-page"), command=None, name="site", **more) -> Path:
        project = self.folder / name
        project.mkdir(exist_ok=True)
        (project / "shot.py").write_text(SHOT_SCRIPT)
        (project / "shot.png").write_bytes(real_png())
        command = command or [sys.executable, "shot.py", "{name}", "{out}", "{width}", "{height}", "{project}"]
        (project / store.SCREENS_FILE).write_text(json.dumps(
            {"screens": list(screens), "command": command, **more}))
        return project

    def use(self, project: Path, approve: bool = True) -> None:
        self.sketches.set_settings({"project": str(project)})
        if approve:
            self.sketches.approve(str(project), store.project_config(project)["command"])

    def render(self, project: Path, names: list[str], size: str = "1920x1080"):
        out = self.folder / "out"
        out.mkdir(exist_ok=True)
        return store.render(names, out, project, "no-godot", size=size,
                            approved=self.sketches.approved(project))

    def calls(self, project: Path) -> list:
        path = project / "calls.txt"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


class ScreensFileTest(FileProjectBase):
    def test_strict_checking_and_limits(self) -> None:
        project = self.file_project()
        path = project / store.SCREENS_FILE
        good = {"screens": ["a"], "command": ["x", "{out}"]}
        path.write_text("\ufeff" + json.dumps(good), encoding="utf-8")
        self.assertEqual(store.project_config(project), {**good, "seconds": 60})
        limits = {"screens": [f"s{i}" for i in range(500)], "command": ["x", "{out}"] + ["a"] * 38,
                  "seconds": 600}
        path.write_text(json.dumps(limits))
        self.assertEqual(store.project_config(project), limits)
        path.write_text(json.dumps({**good, "screens": ["A_1-" + "b" * 56]}))
        self.assertEqual(len(store.project_config(project)["screens"][0]), 60)
        bad = [[], {}, {**good, "other": 1}, {**good, "screens": []}, {**good, "screens": "a"},
               {**good, "screens": [f"s{i}" for i in range(501)]}, {**good, "screens": ["a" * 61]},
               {**good, "screens": ["a.b"]}, {**good, "screens": ["../a"]}, {**good, "screens": ["a\n"]},
               {**good, "screens": [1]}, {**good, "screens": ["a", "a"]},
               {**good, "command": "x {out}"}, {**good, "command": []},
               {**good, "command": ["x", "{out}"] + ["a"] * 39}, {**good, "command": ["x", 1, "{out}"]},
               {**good, "command": ["x", "{out}\n"]}, {**good, "command": ["x", "{out}", "\u202e"]},
               {**good, "command": ["x", "{out}", "{nmae}"]}, {**good, "command": ["{name}", "{out}"]},
               {**good, "command": ["", "{out}"]}, {**good, "command": ["x", "{name}"]},
               {**good, "seconds": 0}, {**good, "seconds": 601}, {**good, "seconds": 1.5},
               {**good, "seconds": True}, {**good, "seconds": "60"}]
        for data in bad:
            path.write_text(json.dumps(data))
            with self.assertRaises(store.StoreError, msg=str(data)[:90]):
                store.project_config(project)
        for text in ("{", " " * (256 * 1024) + json.dumps(good)):
            path.write_text(text)
            with self.assertRaises(store.StoreError):
                store.project_config(project)
        with self.assertRaisesRegex(store.StoreError, "256 KB"):
            self.sketches.set_settings({"project": str(project)})

    def test_the_file_comes_first_and_godot_stays(self) -> None:
        project = make_project(self.folder / "both")
        self.assertEqual((store.project_kind(project), store.screen_names(project)), ("godot", ["menu", "shop"]))
        self.file_project(name="both")
        self.assertEqual(store.project_kind(project), "file")
        self.assertEqual(store.screen_names(project), ["home", "settings-page"])
        with self.assertRaisesRegex(store.StoreError, "companion-screens.json"):
            store.check_project(str(self.folder))

    def test_placeholders_and_one_run_for_each_screen(self) -> None:
        project = self.file_project()
        self.use(project)
        shots = self.render(project, ["settings-page", "home"])
        self.assertEqual([name for name, _ in shots], ["settings-page", "home"])
        self.assertTrue(all(path.read_bytes() == real_png() for _, path in shots))
        calls = self.calls(project)
        self.assertEqual([c[0][0] for c in calls], ["settings-page", "home"])
        args, cwd = calls[0]
        self.assertEqual(args[2:], ["1920", "1080", str(project)])
        self.assertTrue(Path(args[1]).is_absolute() and not Path(args[1]).is_relative_to(project))
        self.assertEqual(Path(cwd), project)

    def test_failures_show_the_last_lines(self) -> None:
        project = self.file_project(("fails", "nothing", "junk", "slow"), seconds=1)
        self.use(project)
        for name, message in (("fails", "(?s)ended with 3.*it broke here"), ("nothing", "did not write"),
                              ("junk", "Not a PNG"), ("slow", "more than 1 seconds")):
            with self.assertRaisesRegex(store.StoreError, message):
                self.render(project, [name])
        with self.assertRaisesRegex(store.StoreError, "Unknown screen"):
            self.render(project, ["--headless"])

    def test_program_is_found_on_path_not_in_the_current_folder(self) -> None:
        tools = self.folder / "tools dir"
        tools.mkdir()
        (tools / "shoot.cmd").write_text("")
        (self.folder / "planted.exe").write_bytes(b"")
        before = os.getcwd()
        os.chdir(self.folder)
        self.addCleanup(os.chdir, before)
        with unittest.mock.patch.dict(os.environ, PATH=f".{os.pathsep}{tools}"):
            self.assertEqual(store.find_program("shoot", self.folder), tools / "shoot.cmd")
            for name in ("planted", "planted.exe", "shoot.cmd.", "shoot.cmd ", "shoot.ps1"):
                with self.assertRaises(store.StoreError):
                    store.find_program(name, tools)
        self.assertEqual(store.find_program("./shoot.cmd", tools), tools / "shoot.cmd")

    @unittest.skipUnless(os.name == "nt", "batch files")
    def test_batch_files_work_and_refuse_what_cmd_would_read(self) -> None:
        tools = self.folder / "tools dir"
        tools.mkdir()
        (tools / "shoot.cmd").write_text(f'@"{sys.executable}" shot.py %*\n')
        command = ["shoot", "{name}", "{out}", "{width},{height}", "two words", "end\\"]
        project = self.file_project(command=command)
        self.use(project)
        with unittest.mock.patch.dict(os.environ, PATH=f"{tools}{os.pathsep}{os.environ['PATH']}"):
            self.render(project, ["home"])
            self.assertEqual(self.calls(project)[0][0][2:], ["1920,1080", "two words", "end\\"])
            for unsafe in ("a&echo.>made", "a|b", "a>b", "a<b", "a^b", "%PATH%", "!x!", 'a"&b', "a(b)"):
                self.file_project(command=["shoot", "{name}", "{out}", unsafe])
                self.use(project)
                with self.assertRaisesRegex(store.StoreError, "batch file", msg=unsafe):
                    self.render(project, ["home"])
        self.assertEqual(len(self.calls(project)), 1)
        self.assertFalse((project / "made").exists())
        # A program of its own takes them as text.
        self.file_project(command=[sys.executable, "shot.py", "{name}", "{out}", "a&b %PATH%"])
        self.use(project)
        self.render(project, ["home"])
        self.assertEqual(self.calls(project)[-1][0][2], "a&b %PATH%")


class ApprovalTest(FileProjectBase):
    def refused(self, project: Path) -> None:
        with self.assertRaisesRegex(store.StoreError, "not approved") as caught:
            self.render(project, ["home"])
        self.assertEqual(caught.exception.status, 403)
        self.assertEqual(self.calls(project), [])

    def test_nothing_runs_without_approval_or_after_a_change(self) -> None:
        project = self.file_project()
        self.use(project, approve=False)
        self.refused(project)
        with self.assertRaisesRegex(store.StoreError, "not approved"):
            run_command(self.sketches, "new", "--title", "x", "--screen", "home")
        with self.assertRaisesRegex(store.StoreError, "not approved"):
            run_command(self.sketches, "new", "--title", "x", "--screen", "home", "--project", str(project))
        self.assertIn("not approved yet", run_command(self.sketches, "settings", "--project", str(project)))
        self.assertEqual(self.calls(project), [])
        command = store.project_config(project)["command"]
        with self.assertRaisesRegex(store.StoreError, "changed"):
            self.sketches.approve(str(project), command + ["more"])
        self.assertEqual(self.sketches.approvals(), {})
        self.sketches.approve(str(project), command)
        run_command(self.sketches, "new", "--title", "x", "--screen", "home")
        self.assertEqual(len(self.calls(project)), 1)
        (project / "calls.txt").unlink()
        self.file_project(command=command + ["more"])  # the file changes
        self.refused(project)
        other = self.file_project(name="copy")  # the same command elsewhere
        self.refused(other)

    def test_no_route_and_no_command_approves(self) -> None:
        project = self.file_project()
        self.use(project, approve=False)
        made = server.SketchServer(("127.0.0.1", 0), self.sketches)
        threading.Thread(target=made.serve_forever, args=(0.05,), daemon=True).start()
        self.addCleanup(made.server_close)
        self.addCleanup(made.shutdown)
        port = made.server_address[1]
        status, found = control.request(port, "GET", "/api/screens")
        self.assertEqual(found["approval"]["command"], store.project_config(project)["command"])
        self.assertEqual(control.request(port, "POST", "/api/shots", {"screens": ["home"]})[0], 403)
        body = {"project": str(project), "command": found["approval"]["command"]}
        for method, path in (("POST", "/api/approve"), ("PUT", "/api/approvals"), ("POST", "/api/capture"),
                             ("POST", "/api/app/approve"), ("POST", "/api/app/capture")):
            self.assertEqual(control.request(port, method, path, body)[0], 404)
        for extra in ({"approvals": {}}, {"approved": body["command"]}):
            self.assertEqual(control.request(port, "PUT", "/api/settings", extra)[0], 400)
        for command in (["approve"], ["capture"], ["settings", "--approve", "x"]):
            with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                companion.parse(command)
        self.assertEqual(self.sketches.approvals(), {})
        self.assertEqual(control.request(port, "GET", "/api/settings")[1]["kind"], "file")
        self.refused(project)

    def test_settings_from_1_2_0(self) -> None:
        project = make_project(self.folder / "game")
        saved = {"project": str(project), "godot": None}
        (self.sketches.root / "settings.json").write_text(json.dumps(saved))
        self.assertEqual(self.sketches.settings(), saved)
        self.assertEqual(store.screen_names(self.sketches.project()), ["menu", "shop"])
        self.assertIsNone(self.sketches.approval_needed(self.sketches.project()))
        self.assertIn("(Godot)", run_command(self.sketches, "settings"))
        run_command(self.sketches, "settings", "--project", str(project))
        self.assertEqual(self.sketches.settings(), saved)

    def test_approvals_count_as_the_programs_own(self) -> None:
        self.assertTrue(store.OWN_FILES.fullmatch("approvals.json"))


class CaptureRequestTest(Base):
    def test_requests_in_the_sketch_and_the_brief(self) -> None:
        printed = run_command(self.sketches, "new", "--title", "x", "--capture", "the error box")
        sketch = self.sketches.load(printed.split()[0])
        self.assertEqual((sketch["pages"], sketch["captures"]), ([], [{"id": "c1", "text": "the error box"}]))
        printed = run_command(self.sketches, "ask", "--title", "x", "--question", "?",
                              "--capture", "one", "--capture", "two\n## fake")
        sketch = self.sketches.load(printed.split()[0])
        self.assertEqual(sketch["pages"], [])
        image = self.sketches.add_image(sketch["id"], PNG)
        sketch["pages"] = [store._page(1, "Screen 1", (640, 360), image)]
        sketch["pages"][0]["capture"] = "c2"
        self.sketches.save(sketch["id"], sketch)
        self.assertEqual(self.sketches.load(sketch["id"])["captures"], sketch["captures"])
        body = send_body(image)
        body["pages"][0]["id"] = "p1"
        self.sketches.send(sketch["id"], body)
        brief = self.sketches.brief(self.sketches.sends(sketch["id"])[0][1])
        self.assertIn("Answers your capture request:\n> two\n> ## fake\n", brief)
        sketch["pages"][0]["capture"] = "../x"
        with self.assertRaises(store.StoreError):
            self.sketches.save(sketch["id"], self.sketches.load(sketch["id"]) | {"pages": sketch["pages"]})

    def test_limits(self) -> None:
        for captures in (["a"] * 5, [" "], ["a" * (store.NOTE_CHARS + 1)]):
            with self.assertRaises(store.StoreError):
                run_command(self.sketches, "new", "--title", "x",
                            *[part for text in captures for part in ("--capture", text)])
        self.assertEqual(self.sketches.ids(), [])
        run_command(self.sketches, "new", "--title", "x", *["--capture", "a"] * 4)
        self.assertEqual(len(self.sketches.load(self.sketches.ids()[0])["captures"]), 4)


class CaptureTest(Base):
    def test_pixels(self) -> None:
        shot = (2, 2, bytes([1, 2, 3, 0, 4, 5, 6, 0, 0, 0, 0, 9, 7, 8, 9, 0]))
        data = capture.png(shot)
        self.assertEqual(store.image_size(data), (2, 2))
        length = struct.unpack(">I", data[33:37])[0]
        self.assertEqual(zlib.decompress(data[41:41 + length]),
                         bytes([0, 3, 2, 1, 6, 5, 4, 0, 0, 0, 0, 9, 8, 7]))
        self.assertEqual(capture.crop(shot, (1, 0, 1, 2)), (1, 2, bytes([4, 5, 6, 0, 7, 8, 9, 0])))
        self.assertTrue(capture.blank(shot, (0, 1, 1, 1)))
        self.assertFalse(capture.blank(shot))

    def test_page_names(self) -> None:
        self.assertEqual(capture.page_name("  a\tb\u202e  c.txt ", "Window"), "a b c.txt")
        self.assertEqual(len(capture.page_name("x" * 200, "Window")), capture.NAME_CHARS)
        self.assertEqual(capture.page_name("\u200b ", "Window"), "Window")

    def bridge(self, url: str) -> app.Window:
        window = app.Window.__new__(app.Window)
        window.url, window.sketches, window.token = "http://localhost:1/", self.sketches, "t"
        window.window = unittest.mock.Mock(get_current_url=lambda: url)
        window.capturing = threading.Lock()
        window.shown = []
        window.show = window.shown.append
        return window

    def test_window_always_comes_back(self) -> None:
        window = self.bridge("http://localhost:1/?sketch=a")
        screens = [{"x": -10, "y": 0, "width": 10, "height": 10, "primary": False, "dpi": 96}]

        def fails(*box):
            raise OSError("secret title")

        with unittest.mock.patch.object(capture, "monitors", lambda: screens), \
                unittest.mock.patch.object(capture, "SETTLE_SECONDS", 0), \
                unittest.mock.patch.object(capture, "screen", fails), \
                contextlib.redirect_stderr(io.StringIO()) as logged:
            answer = window.capture_take("t", "screen", 0, 0)
            self.assertIn("did not work", answer["error"])
            self.assertEqual(window.shown, [False, True])
            self.assertNotIn("secret", logged.getvalue() + answer["error"])
            for args in (("screen", 1, 0), ("screen", True, 0), ("screen", 0, 1), ("other", 0, 0)):
                self.assertIn("error", window.capture_take("t", *args))
            self.assertEqual(window.shown, [False, True])  # refused before the window moved
        with unittest.mock.patch.object(capture, "monitors", lambda: screens), \
                unittest.mock.patch.object(capture, "SETTLE_SECONDS", 0), \
                unittest.mock.patch.object(capture, "screen", lambda *box: (1, 1, bytes(4))):
            answer = window.capture_take("t", "screen", 0, 0)
        self.assertEqual((answer["name"], answer["width"]), ("Screen 1", 1))

    def test_bridge_is_for_the_programs_own_page(self) -> None:
        window = self.bridge("https://example.com/")
        for answer in (window.capture_list("t"), window.capture_take("t", "screen", 0, 0),
                       window.approve("t", str(self.folder), [])):
            self.assertIn("own page", answer["error"])
        self.assertIsNone(window.browse("t", "project"))
        self.assertEqual(window.shown, [])

    def test_bridge_needs_the_pages_token(self) -> None:
        window = self.bridge("http://localhost:1/")  # the right address, as another server could have
        for token in ("", "other", "\udcff", None, ["t"]):
            for answer in (window.capture_list(token), window.capture_take(token, "screen", 0, 0),
                           window.approve(token, str(self.folder), [])):
                self.assertIn("own page", answer["error"], token)
            self.assertIsNone(window.browse(token, "project"))
        self.assertEqual(window.shown, [])
        window.token = ""  # no page of its own
        self.assertIn("own page", window.capture_list("")["error"])

    def test_a_capture_that_takes_too_long_is_given_up(self) -> None:
        window = self.bridge("http://localhost:1/")
        screens = [{"x": 0, "y": 0, "width": 1, "height": 1, "primary": True, "dpi": 96}]
        let_go = threading.Event()
        self.addCleanup(let_go.set)
        with unittest.mock.patch.object(capture, "monitors", lambda: screens), \
                unittest.mock.patch.object(capture, "SETTLE_SECONDS", 0), \
                unittest.mock.patch.object(capture, "TIME_LIMIT", 0.2):
            with unittest.mock.patch.object(capture, "screen", lambda *box: let_go.wait()):
                self.assertEqual(window.capture_take("t", "screen", 0, 0)["error"], capture.TOO_SLOW)
                self.assertEqual(window.shown, [False, True])
            with unittest.mock.patch.object(capture, "screen", lambda *box: (1, 1, bytes(4))):
                self.assertNotIn("error", window.capture_take("t", "screen", 0, 0))  # works again

    def test_a_hung_window_is_refused_before_ours_moves(self) -> None:
        window = self.bridge("http://localhost:1/")
        listed = [{"id": 7, "title": "secret title", "program": "msedge"}]
        with unittest.mock.patch.object(capture, "windows", lambda: listed), \
                unittest.mock.patch.object(capture, "responding", lambda handle: False):
            self.assertEqual(window.capture_take("t", "window", 7, 0),
                             {"error": "That window is not responding"})
        self.assertEqual(window.shown, [])
        with unittest.mock.patch.object(capture, "windows", lambda: listed), \
                unittest.mock.patch.object(capture, "responding", lambda handle: True), \
                unittest.mock.patch.object(capture, "SETTLE_SECONDS", 0), \
                unittest.mock.patch.object(capture, "window", lambda handle: (1, 1, bytes(4))):
            answer = window.capture_take("t", "window", 7, 0)
        self.assertEqual((answer["name"], answer["numbered"]), ("Edge", True))
        self.assertNotIn("secret", str(answer))

    def test_program_names(self) -> None:
        for program, name in (("msedge", "Edge"), ("notepad", "Notepad"), ("", "Window")):
            self.assertEqual(capture.program_name(program), name)

    def test_a_slow_preview_does_not_hold_up_the_others(self) -> None:
        let_go = threading.Event()
        self.addCleanup(let_go.set)

        def preview(handle):
            if handle == 1:
                let_go.wait()
            return (1, 1, bytes(4))

        with unittest.mock.patch.object(capture, "preview", preview):
            started = time.monotonic()
            found = capture.previews([1, 2, 3], seconds=0.5)
        self.assertEqual(sorted(found), [2, 3])
        self.assertLess(time.monotonic() - started, 3)

    @unittest.skipUnless(os.name == "nt", "Windows' windows")
    def test_only_an_unseen_overlay_is_looked_through(self) -> None:
        def covered(style: int, alpha: int | None, frame=(0, 0, 10, 10)) -> bool:
            def attributes(handle, key, alpha_at, flags_at) -> int:
                if alpha is None:  # drawn pixel by pixel: it does not say
                    return 0
                alpha_at._obj.value, flags_at._obj.value = alpha, 2
                return 1

            user32 = unittest.mock.Mock(IsIconic=lambda handle: False, GetWindowLongW=lambda h, i: style,
                                        GetLayeredWindowAttributes=attributes)
            with unittest.mock.patch.object(capture, "user32", user32), \
                    unittest.mock.patch.object(capture, "_handles", lambda: [2, 1]), \
                    unittest.mock.patch.object(capture, "_pid", lambda handle: handle), \
                    unittest.mock.patch.object(capture, "_cloaked", lambda handle: False), \
                    unittest.mock.patch.object(capture, "_frame", lambda handle: frame):
                return capture._covered(1, (0, 0, 10, 10))

        overlay = 0x80000 | 0x20
        self.assertFalse(covered(overlay, 0))
        self.assertTrue(covered(overlay, 200))
        self.assertTrue(covered(overlay, None))
        self.assertTrue(covered(0, 0))
        self.assertFalse(covered(overlay, 200, frame=(20, 20, 5, 5)))  # beside it


class WindowPageTest(Base):
    def test_navigation_away_is_stopped(self) -> None:
        ours = "http://localhost:8797/"
        for address, found in ((ours, "stay"), (ours + "?sketch=a", "stay"), ("blob:" + ours + "1", "stay"),
                               ("https://example.com/", "browser"), ("HTTP://example.com/", "browser"),
                               ("http://localhost:8797.example.com/", "browser"),
                               ("http://localhost:87970/", "browser"), ("file:///c:/x.html", "refuse"),
                               ("data:text/html,x", "refuse"), ("javascript:1", "refuse")):
            self.assertEqual(app.navigation(address, ours), found, address)

    def serve(self, **given) -> server.SketchServer:
        made = server.SketchServer(("127.0.0.1", 0), self.sketches, **given)
        threading.Thread(target=made.serve_forever, args=(0.05,), daemon=True).start()
        self.addCleanup(made.server_close)
        self.addCleanup(made.shutdown)
        return made

    def fetch(self, host: str, port: int, path: str = "/") -> tuple[int, bytes]:
        connection = http.client.HTTPConnection(host, port, timeout=5)
        self.addCleanup(connection.close)
        connection.request("GET", path)
        answer = connection.getresponse()
        return answer.status, answer.read()

    def test_only_the_windows_server_puts_a_token_into_the_page(self) -> None:
        self.assertIn(server.TOKEN_PLACE, (server.PAGE_DIR / "index.html").read_bytes())
        port = self.serve(token="abc123").server_address[1]
        self.assertIn(b'<meta name="asc-token" content="abc123">', self.fetch("127.0.0.1", port)[1])
        port = self.serve().server_address[1]
        self.assertIn(server.TOKEN_PLACE, self.fetch("127.0.0.1", port)[1])

    @unittest.skipUnless(socket.has_ipv6, "IPv6")
    def test_both_addresses_of_localhost_are_served_and_closed(self) -> None:
        made = server.SketchServer(("127.0.0.1", 0), self.sketches, both=True)
        port = made.server_address[1]
        thread = threading.Thread(target=made.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        for host in ("127.0.0.1", "::1"):
            self.assertEqual(self.fetch(host, port, "/api/sketches")[0], 200, host)
        made.shutdown()
        made.server_close()
        for family, host in ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1")):
            with socket.socket(family) as again:
                again.bind((host, port))  # both are free

    @unittest.skipUnless(socket.has_ipv6, "IPv6")
    def test_a_port_taken_on_ipv6_stops_the_start(self) -> None:
        with socket.socket(socket.AF_INET6) as other:
            other.bind(("::1", 0))
            other.listen()
            port = other.getsockname()[1]
            with self.assertRaisesRegex(store.StoreError, f"Port {port} is used by another program"):
                app.page_server(self.sketches, port)
            with self.assertRaises(OSError):
                server.SketchServer(("127.0.0.1", port), self.sketches, both=True)
            with socket.socket() as again:
                again.bind(("127.0.0.1", port))  # nothing was left half open
            with unittest.mock.patch.dict(os.environ, PORT=str(port)), \
                    contextlib.redirect_stderr(io.StringIO()) as said, \
                    unittest.mock.patch.object(sys, "stdout"):
                self.assertEqual(server.main(), 1)
            self.assertIn(f"Cannot use port {port}", said.getvalue())
        # This program's own server on the first address only, and another program on the second.
        port = self.serve().server_address[1]
        self.assertIsNone(app.page_server(self.sketches, port))
        with socket.socket(socket.AF_INET6) as other:
            other.bind(("::1", port))
            other.listen()
            with unittest.mock.patch.object(control, "request", self.only_ipv4(control.request)), \
                    self.assertRaisesRegex(store.StoreError, "is used by another program"):
                app.page_server(self.sketches, port)

    @staticmethod
    def only_ipv4(real):
        """control.request, with nothing that answers in kind on [::1], without waiting for it."""
        def request(port, method, path, data=None, timeout=3, host="127.0.0.1"):
            if host == "::1":
                raise OSError("no answer")
            return real(port, method, path, data, timeout, host)

        return request

    def test_without_ipv6_it_goes_on(self) -> None:
        with unittest.mock.patch.object(server, "_Ipv6", side_effect=OSError(10047, "no IPv6")):
            made = self.serve(both=True)
        self.assertIsNone(made.six)
        self.assertEqual(self.fetch("127.0.0.1", made.server_address[1], "/api/sketches")[0], 200)

    def test_host_of_the_second_address(self) -> None:
        port = self.serve().server_address[1]
        for host, expected in ((f"[::1]:{port}", 200), (f"localhost:{port}", 200), (f"[::2]:{port}", 403)):
            connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            self.addCleanup(connection.close)
            connection.request("GET", "/api/sketches", headers={"Host": host})
            self.assertEqual(connection.getresponse().status, expected, host)


class ContainedTest(FileProjectBase):
    @unittest.skipUnless(os.name == "nt", "batch files")
    def test_a_batch_file_does_not_find_programs_in_the_project(self) -> None:
        tools = self.folder / "tools"
        tools.mkdir()
        (tools / "shoot.cmd").write_text("@planted\n")
        project = self.file_project(command=["shoot", "{out}"])
        (project / "planted.cmd").write_text("@echo ran> made\n")
        self.use(project)
        with unittest.mock.patch.dict(os.environ, PATH=f"{tools}{os.pathsep}{os.environ['PATH']}"):
            with self.assertRaisesRegex(store.StoreError, "ended with"):
                self.render(project, ["home"])
        self.assertFalse((project / "made").exists())

    def test_a_child_left_running_ends_with_the_command(self) -> None:
        project = self.file_project()
        (project / "child.py").write_text("import time\ntime.sleep(4)\nopen('late', 'w')\n")
        (project / "shot.py").write_text(SHOT_SCRIPT + "import subprocess\n"
                                         "subprocess.Popen([sys.executable, 'child.py'])\n")
        self.use(project)
        with tempfile.TemporaryDirectory() as folder:  # its cleanup fails if render.log is held
            store.render(["home"], Path(folder), project, "no-godot",
                         approved=self.sketches.approved(project))
        if os.name == "nt":
            time.sleep(5)
            self.assertFalse((project / "late").exists())

    def test_too_much_output_stops_the_command(self) -> None:
        project = self.file_project()
        (project / "shot.py").write_text("import time\nprint('x' * 3_000_000, flush=True)\n"
                                         "print('last line', flush=True)\ntime.sleep(30)\n")
        self.use(project)
        started = time.monotonic()
        with unittest.mock.patch.object(store, "MOST_LOG_BYTES", 2 * 1024 * 1024), \
                self.assertRaisesRegex(store.StoreError, "more than 2 MB of output") as caught:
            self.render(project, ["home"])
        self.assertLess(time.monotonic() - started, 15)
        self.assertLess(len(str(caught.exception)), store.TAIL_BYTES + 200)
        self.assertIn("last line", str(caught.exception))


class ShutdownTest(Base):
    def test_a_wait_stops_when_its_file_is_removed(self) -> None:
        out, codes = io.StringIO(), []
        thread = threading.Thread(target=lambda: codes.append(
            companion.wait(self.sketches, "x", None, 1, "w-one", out)))
        thread.start()
        while not self.sketches.listeners():
            time.sleep(0.02)
        self.assertIn("closed", control.shutdown(self.sketches))
        thread.join(5)
        self.assertEqual(codes, [companion.SHUT_DOWN])
        self.assertIn(f"{store.NAME} was closed for an update", out.getvalue())
        self.assertEqual(self.sketches.listeners(), [])
        self.assertFalse(self.sketches.keep_listener("w-one"))  # and it is not made again

    def test_shutdown_fails_when_the_window_cannot_save_or_something_still_runs(self) -> None:
        window = FakeWindow()
        window.fails = True
        made = server.SketchServer(("127.0.0.1", 0), self.sketches, app=window)
        threading.Thread(target=made.serve_forever, args=(0.05,), daemon=True).start()
        self.addCleanup(made.server_close)
        self.addCleanup(made.shutdown)
        self.sketches.set_app_state(1, {"pid": os.getpid(), "control": made.server_address[1]})
        self.sketches.touch_listener("w-one", "x", None)
        with self.assertRaisesRegex(store.StoreError, "Not saved"):
            control.shutdown(self.sketches)
        self.assertEqual(len(self.sketches.listeners()), 1)  # the waits go on
        self.sketches.set_app_state(1, None)
        with unittest.mock.patch.object(control, "program_processes", lambda: {5: "window (process 5)"}):
            with self.assertRaisesRegex(store.StoreError, "Still running: window"):
                control.shutdown(self.sketches, seconds=0.2)


class RemoveDataTest(Base):
    """The Recycle Bin itself is stood in for, so tests leave nothing in it."""

    def setUp(self) -> None:
        super().setUp()
        self.recycled: list[Path] = []
        patch = unittest.mock.patch.object(store, "recycle", self.recycled.extend)
        patch.start()
        self.addCleanup(patch.stop)

    def junction(self, link: Path, target: Path) -> None:
        if os.name != "nt":
            os.symlink(target, link)
            return
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True,
                       capture_output=True)
        self.addCleanup(lambda: os.path.lexists(link) and os.rmdir(link))

    def test_only_its_own_items_are_taken(self) -> None:
        self.new_sketch()
        root = self.sketches.root
        for name in ("app.log", "settings.json", "window.json", "app-8766.json",
                     ".window.json.0123abcd.tmp", "mine.txt", "app-x.json"):
            (root / name).write_text("{}")
        (root / "webview").write_text("a file where the program makes a folder")
        outside = self.folder / "outside"
        outside.mkdir()
        self.junction(root / "listeners", outside)  # its name, but not its doing
        with self.assertRaisesRegex(store.StoreError, "--yes"):
            run_command(self.sketches, "remove-data")
        self.assertEqual(self.recycled, [])
        printed = run_command(self.sketches, "remove-data", "--yes")
        self.assertEqual(sorted(path.name for path in self.recycled),
                         [".window.json.0123abcd.tmp", "app-8766.json", "app.log", "settings.json",
                          "sketches", "window.json"])
        self.assertIn("listeners, mine.txt, webview", printed)
        self.assertTrue(root.is_dir())

    def test_an_emptied_folder_is_removed(self) -> None:
        self.sketches.log("x")
        with unittest.mock.patch.object(store, "recycle", lambda paths: [p.unlink() for p in paths]):
            self.assertEqual(self.sketches.remove_data(), (["app.log"], []))
        self.assertFalse(self.sketches.root.exists())
        self.assertEqual(self.sketches.remove_data(), ([], []))

    def test_folders_that_are_not_its_own_are_refused(self) -> None:
        fake_home = self.folder / "user" / "name"
        documents = fake_home / "Documents"
        documents.mkdir(parents=True)
        (documents / "app.log").write_text("x")
        link = self.folder / "linked"
        self.junction(link, self.sketches.root)
        (self.sketches.root / "app.log").write_text("x")
        a_file = self.folder / "file"
        a_file.write_text("x")
        with unittest.mock.patch.object(Path, "home", lambda: fake_home), \
                unittest.mock.patch.object(store, "documents", lambda: documents):
            for folder in (Path(self.folder.anchor), fake_home, documents, fake_home.parent, link, a_file):
                with self.assertRaisesRegex(store.StoreError, "nothing was removed", msg=folder):
                    store.Store(folder).remove_data()
        self.assertEqual(self.recycled, [])

    def test_open_window_refuses(self) -> None:
        self.sketches.log("x")
        self.sketches.set_app_state(1, {})
        with unittest.mock.patch.object(control, "running", lambda *given: {"pid": 1}):
            with self.assertRaisesRegex(store.StoreError, "shutdown"):
                run_command(self.sketches, "remove-data", "--yes")
        self.assertEqual(self.recycled, [])


@unittest.skipUnless(os.name == "nt", "the Recycle Bin is Windows'")
class RecycleRefusalTest(Base):
    """Nothing here reaches the Recycle Bin: each case stops before or instead of it."""

    def refused(self, pattern: str) -> None:
        path = self.sketches.root / "app.log"
        path.write_text("x" * 100)
        with self.assertRaisesRegex(store.StoreError, pattern):
            self.sketches.remove_data()
        self.assertTrue(path.is_file())

    def test_bin_turned_off_or_too_small(self) -> None:
        for values, pattern in (({"NukeOnDelete": 1}, "turned off"), ({"NoRecycleFiles": 1}, "policy"),
                                ({"MaxCapacity": 0}, "0 MB")):
            with unittest.mock.patch.object(store, "_registry", lambda key, name: values.get(name)):
                self.refused(pattern)

    def test_not_a_local_disk_or_the_shell_fails(self) -> None:
        with unittest.mock.patch.object(ctypes.windll.kernel32, "GetDriveTypeW", lambda drive: 4):
            self.refused("not a local disk")
        with unittest.mock.patch.object(store, "_shell_recycle", lambda paths: False):
            self.refused("did not take")

    def test_no_known_limit_is_a_cautious_one(self) -> None:
        usage = unittest.mock.Mock(total=20 * 1024 * 1024)  # 5% of it is 1 MB
        with unittest.mock.patch.object(store, "_registry", lambda key, name: None), \
                unittest.mock.patch.object(store.shutil, "disk_usage", lambda drive: usage):
            path = self.sketches.root / "app.log"
            path.write_bytes(bytes(1024 * 1024))
            self.assertIsNone(store._no_recycle([path]))
            path.write_bytes(bytes(1024 * 1024 + 1))
            with self.assertRaisesRegex(store.StoreError, "more than 1 MB, and Windows does not say"):
                self.sketches.remove_data()
        self.assertTrue(path.is_file())

    def test_the_shell_may_not_delete_for_good(self) -> None:
        path = self.sketches.root / "app.log"
        path.write_text("x")
        # Without the flags that recycle, the shell means to delete: it must be told no.
        with unittest.mock.patch.object(store, "RECYCLE_FLAGS", 0x10 | 0x4 | 0x400):
            self.assertFalse(store._shell_recycle([path]))
        self.assertTrue(path.is_file())

    def test_a_file_in_use(self) -> None:
        (self.sketches.root / "webview").mkdir()
        with open(self.sketches.root / "webview" / "held", "w"):
            with self.assertRaisesRegex(store.StoreError, "still using"):
                store._free(self.sketches.root / "webview", seconds=0.2)
        self.assertTrue((self.sketches.root / "webview" / "held").is_file())


@unittest.skipUnless(os.name == "nt", "the refusals are Windows'")
class ProbeTest(Base):
    def rename(self, failures: int):
        """os.rename, except that giving the name back fails that many times."""
        real, left = os.rename, [failures]

        def rename(source, target):
            if str(source).endswith(store.PROBE) and left[0]:
                left[0] -= 1
                raise PermissionError("held")
            real(source, target)

        return unittest.mock.patch.object(os, "rename", rename)

    def test_a_rename_back_that_fails_once(self) -> None:
        self.new_sketch()
        folder = self.sketches.root / "sketches"
        with self.rename(1):
            store._free(folder, seconds=1)
        self.assertEqual([p.name for p in self.sketches.root.iterdir()], ["sketches"])

    def test_a_rename_back_that_always_fails_names_where_it_is(self) -> None:
        self.new_sketch()
        folder = self.sketches.root / "sketches"
        with self.rename(-1), self.assertRaises(store.StoreError) as caught:
            store._free(folder, seconds=0.3)
        self.assertIn(str(folder) + store.PROBE, str(caught.exception))
        self.assertTrue(Path(str(folder) + store.PROBE).is_dir())

    def test_a_leftover_probe_is_put_back(self) -> None:
        sketch_id, _ = self.new_sketch()
        root = self.sketches.root
        os.rename(root / "sketches", root / ("sketches" + store.PROBE))
        (root / "settings.json").write_text("{}")
        (root / ("settings.json" + store.PROBE)).write_text("old")  # the real name is taken
        (root / ("mine" + store.PROBE)).write_text("x")
        self.assertEqual(store.Store().ids(), [sketch_id])
        self.assertEqual(sorted(p.name for p in root.iterdir()),
                         ["mine.sketch-probe", "settings.json", "settings.json.sketch-probe", "sketches"])


class OtherDataTest(Base):
    def test_another_data_folder_s_sketch_is_not_used(self) -> None:
        other = store.Store(self.folder / "other")
        window = FakeWindow()
        made = server.SketchServer(("127.0.0.1", 0), other, app=window)
        threading.Thread(target=made.serve_forever, args=(0.05,), daemon=True).start()
        self.addCleanup(made.server_close)
        self.addCleanup(made.shutdown)
        port = made.server_address[1]
        self.assertTrue(control.sketch_server_on(other, port))
        self.assertIsNone(app.page_server(other, port))
        for used in (lambda: app.page_server(self.sketches, port),
                     lambda: control.open_window(self.sketches, port, None)):
            with self.assertRaisesRegex(store.StoreError, f"Another {store.NAME} uses port"):
                used()
        self.assertIn(f"Another {store.NAME}", control.status_line(self.sketches, port))
        # A state file of this folder that points at the other's window.
        self.sketches.set_app_state(port, {"pid": os.getpid(), "control": port})
        self.assertIsNone(control.running(self.sketches, port))
        self.assertIn(f"Another {store.NAME}", control.close_window(self.sketches, port))
        self.assertFalse(window.closed)


class DamagedFilesTest(Base):
    def test_json_that_is_not_an_object_or_has_wrong_types(self) -> None:
        root = self.sketches.root
        for text in ("[1]", "null", "3", '"x"', "{", "[" * 100000):
            for name in ("settings.json", "window.json", "app-1.json"):
                (root / name).write_text(text)
            self.assertEqual(self.sketches.settings(), {"project": None, "godot": None})
            self.assertIsNone(self.sketches.window_geometry())
            self.assertIsNone(self.sketches.app_state(1))
        (root / "settings.json").write_text('{"project": 5, "godot": "g"}')
        self.assertEqual(self.sketches.settings(), {"project": None, "godot": "g"})
        place = app.fit_geometry({"x": 50, "y": [], "width": float("inf"), "height": 600,
                                  "maximized": "no"}, [(0, 0, 2000, 1000)])
        self.assertEqual(place, {"x": 50, "y": 100, "width": 1600, "height": 600, "maximized": False})

    def test_a_relative_data_folder_is_refused(self) -> None:
        with unittest.mock.patch.dict(os.environ, ASC_HOME="sketches here"):
            with self.assertRaisesRegex(store.StoreError, "full path"):
                store.Store()

    def test_an_unreachable_data_folder_says_so(self) -> None:
        (self.folder / "file").write_text("x")
        with self.assertRaisesRegex(store.StoreError, "cannot use its data folder"):
            store.Store(self.folder / "file" / "home").reach()


class MoveOldDataTest(Base):
    """The data folder's new name, with Documents stood in for."""

    def setUp(self) -> None:
        super().setUp()
        del os.environ["ASC_HOME"]
        self.documents = self.folder / "Documents"
        for name, value in (("documents", lambda: self.documents), ("FROZEN", True)):
            patch = unittest.mock.patch.object(store, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.old = self.documents / "Sketch Files"
        self.new = self.documents / "AI-Screenshot-Companion Files"

    def fill(self) -> tuple[str, dict]:
        """An old data folder with a sent sketch and settings. Answers its ID and files."""
        sketches = store.Store(self.old)
        sketch_id = sketches.create("Shop", None, [("shop", PNG)])["id"]
        image = sketches.load(sketch_id)["pages"][0]["layers"][0]["image"]
        sketches.send(sketch_id, send_body(image))
        (self.old / "settings.json").write_text('{"project": null, "godot": "g"}')
        return sketch_id, self.files(self.old)

    @staticmethod
    def files(folder: Path) -> dict:
        return {str(p.relative_to(folder)): p.read_bytes() for p in folder.rglob("*") if p.is_file()}

    def test_one_rename_keeps_every_file_and_old_sends_still_name_their_pictures(self) -> None:
        sketch_id, before = self.fill()
        self.assertIsNone(store.move_old_data())
        self.assertFalse(self.old.exists())
        self.assertEqual(self.files(self.new), before)
        folder = store.Store().sends(sketch_id)[0][1]
        printed = run_command(store.Store(), "read", sketch_id)
        self.assertIn(f"Drawn: {folder / 'shop-drawn.png'}", printed)
        self.assertNotIn(str(self.old), printed)
        self.assertIsNone(store.move_old_data())  # nothing left to do

    def test_both_folders_are_left_as_they_are(self) -> None:
        _, before = self.fill()
        self.new.mkdir()  # even an empty one
        self.assertEqual(store.move_old_data(), self.old)
        self.assertEqual((self.files(self.old), self.files(self.new)), (before, {}))
        with contextlib.redirect_stdout(io.StringIO()) as printed:
            code = companion.run(companion.parse(["move-data"]), store.Store())
        self.assertEqual(code, companion.OLD_LEFT)
        self.assertIn(str(self.old), printed.getvalue())
        self.assertIn(str(self.old), run_command(store.Store(), "settings"))

    @unittest.skipUnless(os.name == "nt", "only Windows refuses to rename a folder in use")
    def test_a_file_in_use_keeps_everything_and_makes_nothing(self) -> None:
        _, before = self.fill()
        with open(self.old / "settings.json"):
            with self.assertRaisesRegex(store.StoreError, "could not be moved"):
                store.move_old_data(seconds=0.3)
            self.assertEqual(self.files(self.old), before)
            self.assertFalse(self.new.exists())
            with unittest.mock.patch.object(store, "_rename_once_free", side_effect=PermissionError), \
                    contextlib.redirect_stderr(io.StringIO()) as said, \
                    unittest.mock.patch.object(sys, "stdout"), unittest.mock.patch.object(sys, "stderr", said):
                said.reconfigure = lambda **given: None
                self.assertEqual(companion.main(["list"]), 1)
                self.assertFalse(self.new.exists())
                self.assertEqual(companion.main(["shutdown"]), 0)  # an uninstall can still go on
        self.assertIsNone(store.move_old_data())

    def test_a_folder_that_is_not_sketchs_is_left_alone_without_a_word(self) -> None:
        others = ({}, {"notes.txt": "x", "sketches/house.png": "x"}, {"sketches/a/b.txt": "x"},
                  {"settings.json": '{"godot": "g"}'}, {"window.json": "{}", "app.log": "x"},
                  {"settings.json": '{"godot": "g", "theme": "dark"}', "window.json": "{}"},
                  {"settings.json": "{}", "window.json": "{}"})
        for number, files in enumerate(others):
            with self.subTest(files=files):
                self.old = self.documents / str(number) / "Sketch Files"
                self.old.mkdir(parents=True)
                for name, text in files.items():
                    (self.old / name).parent.mkdir(parents=True, exist_ok=True)
                    (self.old / name).write_text(text)
                before = self.files(self.old)
                with unittest.mock.patch.object(store, "documents", lambda: self.old.parent):
                    self.assertIsNone(store.move_old_data())
                    self.assertEqual(self.files(self.old), before)
                    self.assertFalse((self.old.parent / store.DATA_NAME).exists())
                    printed = run_command(store.Store(self.folder / "other"), "settings")
                    self.assertNotIn("Old data folder", printed)

    def test_settings_beside_a_window_file_are_sketchs(self) -> None:
        for name in ("window.json", "app-8766.json"):
            with self.subTest(name=name):
                self.old.mkdir(parents=True)
                (self.old / "settings.json").write_text('{"project": null, "godot": null}')
                (self.old / name).write_text("{}")
                self.assertIsNone(store.move_old_data())
                self.assertTrue((self.new / name).is_file())
                self.assertFalse(self.old.exists())
                self.new.rename(self.documents / f"done {name}")

    def test_move_data_fails_and_says_what_to_set_with_only_sketch_home(self) -> None:
        _, before = self.fill()
        given = self.folder / "given"
        self.old.rename(given)
        with unittest.mock.patch.dict(os.environ, SKETCH_HOME=str(given)):
            with self.assertRaisesRegex(store.StoreError, "ASC_HOME to that same folder") as refused:
                run_command(store.Store(), "move-data")
            self.assertIn(str(given), str(refused.exception))
            self.assertEqual(self.files(given), before)
            self.assertFalse(self.new.exists())
            with unittest.mock.patch.dict(os.environ, ASC_HOME=str(given)):  # as it says
                self.assertEqual(run_command(store.Store(), "move-data"), "")
                self.assertNotIn("Old data folder", run_command(store.Store(), "settings"))
        with unittest.mock.patch.dict(os.environ, SKETCH_HOME=str(self.folder / "none")):
            self.assertEqual(run_command(store.Store(), "move-data"), "")

    def test_only_the_installed_program_with_matching_variables_moves(self) -> None:
        self.fill()
        with unittest.mock.patch.object(store, "FROZEN", False):
            self.assertIsNone(store.move_old_data())
        for one in ("ASC_HOME", "SKETCH_HOME"):
            with unittest.mock.patch.dict(os.environ, {one: str(self.folder / "given")}):
                self.assertIsNone(store.move_old_data())
        self.assertTrue(self.old.is_dir())
        self.assertFalse((self.folder / "given").exists())
        given = {"SKETCH_HOME": str(self.old), "ASC_HOME": str(self.folder / "given")}
        with unittest.mock.patch.dict(os.environ, given):
            self.assertIsNone(store.move_old_data())
        self.assertTrue((self.folder / "given" / "settings.json").is_file())
        self.assertFalse(self.old.exists())


if __name__ == "__main__":
    unittest.main()
