# AI-Screenshot-Companion: design

The technical contract. AI-Screenshot-Companion is a Windows program for drawing on screenshots and passing the result to an AI agent, which can also open it to ask a question that is easier to answer by drawing. One saved drawing is called "a sketch". It works with any program: the window captures windows and screens, and a project folder can say how to make pictures of its screens. What is sent goes to whichever AI the person uses.

AI-Screenshot-Companion.exe shows a local page in its own window. The page is Python standard library and plain JavaScript, so from source `python server.py` also serves it to a browser; only building the program needs packages (`requirements.txt`). The page loads nothing from the internet.

| File | Holds |
|---|---|
| `store.py` | Sketches and settings on disk: the only code that reads or writes the data folder |
| `server.py` | Web server on 127.0.0.1 and [::1], port from `PORT`, default 8766 |
| `companion.py` | Commands for the AI and the installer: `ai-screenshot-companion-cli.exe` when installed |
| `index.html`, `style.css`, `app.js` | The page |
| `app.py` | AI-Screenshot-Companion.exe: the window |
| `capture.py` | Pictures of windows and screens, for the window |
| `control.py` | Talking to a running window, for `companion.py` and a second start; shutting down |
| `build.py`, `companion.spec`, `requirements.txt` | Building the programs and the installer |
| `installer.iss` | The installer and uninstaller (Inno Setup 6) |
| `VERSION` | The version, used by the programs and the installer |
| `test_companion.py` | Tests: `python test_companion.py` |
| `make_icon.py`, `companion.ico` | The icon |
| `third-party-licenses.md` (in `docs/`) | Licences of what is in the built program; installed with it |

## Files on disk
Everything the program keeps is in one data folder: `AI-Screenshot-Companion Files` in the user's Documents folder (where Windows says that is, so a redirected or OneDrive folder is followed). On Linux `~/Documents/AI-Screenshot-Companion Files`, or `~/AI-Screenshot-Companion Files` without a Documents folder. `ASC_HOME` names another folder, for tests; it must be a full path. It keeps nothing in AppData or the registry; only Setup and Windows do. A data folder that cannot be reached, such as one on a disconnected network, gives a message and the program does not open.

```
AI-Screenshot-Companion Files/
  sketches/<id>/sketch.json      the editable document
  sketches/<id>/images/<file>    pictures used by it, named by content hash
  sketches/<id>/sent/<n>/        one folder per send: brief.md, send.json, <page>-drawn.png, <page>-original.png
  listeners/<id>.json            sessions waiting for a sketch; touched every second, stale after 5 seconds
  settings.json                  {"project": "<folder>" or null, "godot": "<exe>" or null}
  approvals.json                 {"<project folder>": [the approved command]}; only the window writes it
  app-<port>.json                the open window's process ID and control port
  window.json                    the window's size, position and whether it is maximized
  webview/                       the window's browser storage: colors, sizes, panel choice
  app.log                        errors from the window, newest 100 KB at most
```

A `settings.json` or `window.json` that does not hold a JSON object counts as empty, and a value of the wrong type as missing.

IDs match `^[a-z0-9-]{1,40}$`; image files match `^[0-9a-f]{16}\.(png|jpg|webp)$`. Anything else is refused. JSON is written to a temporary file, then moved into place.

### sketch.json
```json
{
  "id": "20261231-142233-ab12",
  "title": "Shop layout",
  "created": "ISO time", "updated": "ISO time",
  "revision": 3,
  "notes": "the overall note, for the whole set",
  "ask": null,
  "captures": [{"id": "c1", "text": "the error message"}],
  "pages": [
    {"id": "p1", "name": "shop", "width": 1280, "height": 720,
     "note": "the note for this screenshot", "tick": null, "sent": null,
     "layers": [
       {"id": "l1", "name": "Screenshot", "visible": true, "locked": true, "opacity": 1, "image": "0123456789abcdef.png", "objects": []},
       {"id": "l2", "name": "Drawing", "visible": true, "locked": false, "opacity": 1, "image": null, "objects": []}
     ]}
  ]
}
```
- `captures` is only there when an AI asked for captures. A page made with the button of one of them has `"capture": "c1"`.
- `ask` is null, or `{"question": "...", "choices": ["..."], "answered": false}` when an AI made the sketch.
- A page is one screenshot under review. `note`, `tick` and `sent` may be missing in older sketches: "", null and null.
  - `tick`: whether Send ticked includes it. true or false when set by hand, null for automatic: ticked if it is marked or has a note, and is not already sent unchanged. Goes back to null once sent.
  - `sent`: `{"send": 2, "print": "<fingerprint>"}` of the page as it was sent, or null. A different fingerprint now means it was edited since. The page works it out and saves it; undo never changes it, nor `note` and `tick`.
  - The fingerprint covers the note, the size, the starting picture, and each visible layer that holds something: its opacity, picture and objects. Layer and page names, IDs, hidden and empty layers do not count.
- Layers go from bottom to top. `image` is drawn at 0,0 at its own size, under the layer's objects.
- Objects, in page pixels, all with an `id`:
  - `{"type": "pen", "color", "size", "points": [[x, y, pressure], ...]}`
  - `{"type": "erase", "size", "points": [...]}`: removes only what is under it in its own layer
  - `{"type": "highlight", "color", "size", "points": [...]}`: a see-through marker, even where a stroke crosses itself
  - `{"type": "line" | "arrow" | "box" | "ellipse", "color", "size", "x1", "y1", "x2", "y2"}`; box and ellipse may add `"fill": "#rrggbb"`, and `"outline": false` when only filled
  - An `erase` with `"rect": [x, y, width, height]`, no points and size 0 clears a rectangle
  - `{"type": "text", "color", "size", "x", "y", "text"}`: may hold several lines
  - `{"type": "pin", "color", "size", "x", "y", "number"}`, `x`, `y` being the number. May add `"x2", "y2"`: the tip of a dotted arrow from the number to the spot it is about, drawn when the tip is more than 0.75 of the size from the number's centre. Without them it is a plain pin
  - `{"type": "image", "image", "x", "y", "width", "height"}`: a picture pasted into a layer. The paint bucket and moved selections are saved as these too
- The server checks the outer shape, IDs, image names, `note` (text, at most 20000 characters), `tick` and `sent`, and leaves the objects to the page.

## Routes
All bodies and answers are JSON unless noted. Errors are `{"error": "..."}` with a 4xx or 5xx status.

| Route | Does |
|---|---|
| `GET /`, `/app.js`, `/style.css` | The page. `/?sketch=<id>` opens that sketch |
| `GET /api/screens` | `{"screens": ["menu", ...]}` from the chosen project, plus `"approval": {"project", "command"}` while its command is not approved; `{"screens": [], "why": "...", "chosen": false}` if there is none or it cannot be used; `chosen` says whether one is set |
| `GET /api/settings` | `{"project", "godot", "kind": "file", "godot" or null, "found": "<the Godot that would run>" or null, "problem": "why no screens" or null}` |
| `PUT /api/settings` `{"project"?, "godot"?}` | Changes those given (a full path, or null to clear) and answers like GET. 400, changing nothing, if a path cannot be used |
| `POST /api/shots` `{"screens": [...], "size": "1920x1080"}` | `size` is optional: 1280x720 (default), 1920x1080, 2560x1440 or 3840x2160. Starts rendering, one job at a time (409 if busy; 403, running nothing, if the project's command is not approved): `{"job": "..."}`. The previous job and its pictures are deleted |
| `GET /api/shots/<job>` | `{"state": "running" \| "done" \| "failed", "error": "", "images": [{"name": "shop", "url": "/api/shots/<job>/shop.png"}]}` |
| `GET /api/shots/<job>/<name>.png` | The picture |
| `GET /api/sketches` | `{"sketches": [{"id", "title", "updated", "pages": 2, "sends": 1, "asking": true}]}`, newest first |
| `POST /api/sketches` `{"title": "..."}` | A new sketch with no pages; answers with sketch.json |
| `GET /api/sketches/<id>` | sketch.json |
| `PUT /api/sketches/<id>` | Replaces title, notes and pages. Body has the `revision` it was based on; 409 if that is old. Answers `{"revision", "updated"}` |
| `POST /api/sketches/<id>/images` | Body is the picture itself (`image/png`, `image/jpeg`, `image/webp`; at most 32 MB, type checked from its first bytes): `{"image": "<file>"}` |
| `GET /api/sketches/<id>/images/<file>` | The picture |
| `GET /api/listeners` | `{"listeners": [{"id", "label", "sketch"}]}`, live ones only |
| `POST /api/sketches/<id>/send` | See below |
| `GET /api/app` | `{"app": "ai-screenshot-companion", "pid", "data", "window"}`, `data` being a hash of the data folder's path; on the window's control port also `"ready"` and `"sketch"` |
| `POST /api/app/open` `{"sketch": "<id>" or null}` | Window only (409 otherwise): saves, switches to that sketch if given, comes to the front |
| `POST /api/app/close` `{}` | Window only: saves, then closes. An error and still open if it cannot save |

### Sending
```json
{"target": "new", "listener": "<id> or null", "choice": "text or null", "notes": "...",
 "pages": [{"id": "p1", "name": "shop", "note": "...", "marked": true, "drawn": "<file>", "original": "<file> or null", "layers": ["Drawing"],
            "pins": [{"number": 1, "x": 100, "y": 80, "x2": 300, "y2": 200}]}]}
```
`target` is `new` (start a new session) or `this` (carry on in the listening session). The page uploads any picture the sketch does not have yet and the flattened pictures first, through the images route. The server makes the next `sent/<n>/`, copies the pictures in, writes `brief.md`, then writes `send.json` last. It answers `{"send": 1, "delivered": true, "revision": 4, "answered_now": false, "paste": "..."}`.

- `delivered`: the listener read the send. The server waits up to 3 seconds for that when the named listener looks live, because one that was just killed still does. If false, the send is saved and unread, and the page shows the paste line. A listener that is slower can still read it later.
- `answered_now`: this send marked the question answered, which raised `revision`. The page takes over the new revision only then, and only if it is one above its own; otherwise another tab has saved, and the next save must be refused rather than overwrite that work.
- `paste`: one line for a new session of any agent that can read files: the absolute path of `brief.md`, and to read it and the pictures beside it. The paths of the pictures in an old `brief.md` are corrected when `wait` or `read` prints it, so they survive a renamed data folder; the file is not changed.

A page's `pins` lists its numbered pins in picture pixels, sorted by number: `x`, `y` where the number is, and `x2`, `y2` where its arrow points, only with an arrow. The page takes them from the snapshot it sends: pins on visible layers of which at least a quarter of the number is on the picture and not erased. A pin that has become a picture (moved after the eraser cut it, or lifted as part of an area) is not listed. The server takes at most 200 a page, whole numbers no further than 100000 from 0; `pins` may be left out.

A page's `marked` is true if a visible layer has objects, or a visible layer other than the Screenshot one has a picture; it is taken as true if left out. `note` may be left out or empty. `id` may be left out; it says which screenshot of the sketch this is, and the name is used otherwise. `pages` holds only the screenshots being sent, in the order of the strip: one for Send this one, every ticked one for Send ticked. It may be empty only for a sketch with a question. `notes` goes with every send.

An unmarked page with an original needs no `drawn` (`null`), and any given is dropped.

`brief.md` holds the title, target, question and choice if any, then a numbered section for each screenshot (`## 1 of 3: shop`). A screenshot that answers a capture request starts with `Answers your capture request:` and the request, quoted; the server reads which from the saved sketch. Each section has its note directly above the absolute paths of its pictures and its layer names, then the overall note. A screenshot with pins also has, directly after the note:

```
Picture size: 1280x720
Pins:
- 1: points to (300, 200), number at (100, 80)
- 2: at (640, 90)
```
 A screenshot without a note says "No note". Every line of the notes and the question is quoted with `> `; the title, page names, layer names, question and choice are each kept to one line. So nothing written can look like a heading or another screenshot's section. Screenshots that share a name are followed by their place, as in `shop (number 3 in the strip)`. If the sketch has screenshots that were not sent, one line names them. An unmarked page says "No drawing on this page" and lists only its original, or its drawn picture if there is no original.

Sessions waiting for this sketch in particular are listed first and chosen by default; a choice made by hand stays. New, Open and Load the newer one are disabled while a send runs. The question counts as answered whenever `answered_now` is true, whether or not the revision is taken over.

## Review strip
Above the canvas, below the question and above the color row, in place of page tabs. It is how several screenshots are marked up and sent together. At its right end are + (blank page), Rename, Delete and Page....

- **Collapsed:** one row of page names, scrolling sideways. Each has its tick box and small signs for drawn on, has a note, and sent or edited since.
- **Expanded:** the same row as preview cards: a live thumbnail of the flattened page (visible layers with their opacity), the name, the signs, the tick box and the first two lines of the note. The bottom edge drags to resize it (or arrow keys, with the edge focused), up to 45% of the space. Whether it is open, and its height, are remembered in localStorage; below 600px it starts closed, and what is remembered is the wider layout's choice.
- The signs are a pencil (drawn on), three lines (has a note), a tick (sent) and a turning arrow (edited since).
- Clicking a name or card opens that page on the canvas with its own zoom, scroll, layer and note, as it was left (not kept across a reload). Press and drag one to change the order, which undo reverses: a line shows where it will land, the row scrolls near its ends and Esc cancels. Rows in the layers list are reordered the same way. A finger or pen that scrolls the row does not reorder it. Page Up and Page Down go to the previous and next. The open page's card is scrolled into view when the strip or window is resized and after reordering. Undo or redo that lands on another page shows it as it was left, with no area or selection.
- The side panel has "Note for <page>" and, under it, "Overall note". **Send this one** sends the open page, **Send ticked (n)** the ticked ones; the second is disabled at none. While a question is open they read **Answer with this one** and **Answer with ticked (n)**, and with nothing ticked the second reads **Send answer** and sends no pages, which needs a choice or an overall note.

## Installing
`dist/AI-Screenshot-Companion-Setup.exe` installs for the current user, without elevation, to `%LOCALAPPDATA%\Programs\AI-Screenshot-Companion` (there is no folder page): `AI-Screenshot-Companion.exe`, `ai-screenshot-companion-cli.exe`, their shared `_internal` and `third-party-licenses.md`. It adds a Start menu entry, an optional desktop shortcut (ticked at first, remembered on update) and offers to open the program. 64-bit Windows 10 or 11. It needs the WebView2 Runtime, which Windows 11 has; if it is missing Setup says where to get it and downloads nothing.

Installing again updates in place. If the program is open or a session is waiting, Setup first says that it will be saved and closed; Cancel stops the update and closes nothing. A silent install takes OK. Setup then runs the installed `ai-screenshot-companion-cli.exe shutdown` and stops if that fails, then replaces `_internal`. It asks before putting an older version over a newer one. A silent install (`/VERYSILENT /SUPPRESSMSGBOXES`) refuses to go back a version.

Uninstall from Settings > Apps. A window asks to confirm, with an unticked box to also move the sketches and settings to the Recycle Bin (`remove-data --yes`). Cancel only reads the settings, to show the folder: the program stays open and sessions keep waiting. After Uninstall it runs `shutdown`, and stops with nothing removed if that fails; only then are the data (if ticked) and the program removed. It removes the program folder and shortcuts, nothing else. A silent uninstall never deletes data. Settings > Apps runs `unins000.exe /SILENT /ASK`; Setup writes that so that the program's window is the only question, and `unins000.exe` started by hand starts itself again that way.

**A broken install** (one whose `ai-screenshot-companion-cli.exe --version` does not run, as after an update that was cut off) is not asked to shut down: Setup repairs it and the uninstaller removes it. A file that is still in use is then left to Inno to report. The uninstaller cannot move the data in this case; the box is greyed and the data stays.

## Building
```
python build.py [--no-installer] [--test]
```
It makes `build/venv` from `requirements.txt` if missing, builds `dist/AI-Screenshot-Companion/` with PyInstaller, then `dist/AI-Screenshot-Companion-Setup.exe` and `dist/SHA256SUMS.txt` with Inno Setup (`build/inno/ISCC.exe`, or `iscc` on PATH). Raise `VERSION` for a release. `--test` builds `dist/AI-Screenshot-Companion-Setup-Test.exe` from a program of its own in `dist/AI-Screenshot-Companion-Test/`, which installs as "AI-Screenshot-Companion Test" beside the real one. Built in, it keeps its data in `Documents\AI-Screenshot-Companion Test Files`, uses port 8797 and moves from "Sketch Test". Try it with `/DIR=`, `ASC_HOME` and `SKETCH_HOME` set.

## Moving from Sketch
Up to version 1.1.0 the program was called Sketch: installed in `%LOCALAPPDATA%\Programs\Sketch`, with its data in `Sketch Files` and `SKETCH_HOME` for another folder. It has another AppId, so Setup finds it by its uninstall key (`{3D9A7C52-1E84-4B6F-A2D0-5C8E9F147B3A}_is1`, per user).

1. Setup asks (OK / Cancel; a silent install takes OK).
2. It runs the old `sketch-cli.exe shutdown`, and stops with nothing changed if that fails. An old install whose `--version` fails is not asked and does not block Setup.
3. It installs the new files.
4. It runs `ai-screenshot-companion-cli.exe move-data`: one rename of `Sketch Files` to `AI-Screenshot-Companion Files`, if the old folder exists and the new one does not. Nothing is copied, merged or deleted. If both exist, the new one is used and Setup says where the old one is (`settings` also shows it). If the rename fails, or the new program cannot be started, everything stays, the old program is not removed, Setup says so and it ends with exit code 10.
5. It runs the old uninstaller silently, which keeps data, and then makes the new shortcuts.

The installed program makes the same move when it starts, for anyone who missed it in Setup. If the rename fails it says so and does not open, so that it never makes an empty new folder beside the old work. `shutdown` and `remove-data` do not move. From source nothing is ever moved. With `ASC_HOME` or `SKETCH_HOME` set, the move is from the one to the other, and only when both are set. With `SKETCH_HOME` set and not `ASC_HOME`, `move-data` says where the data is and to set `ASC_HOME` to that folder, and fails, so that Setup keeps Sketch.

A folder counts as Sketch's only if it holds a `sketches\<id>\sketch.json`, or a `settings.json` with no other keys than Sketch's beside a `window.json` or `app-<port>.json`. Any other folder of that name is left alone without a word.

## The window
- It serves the page on port 8766 (or `PORT`) and shows `http://localhost:<port>/`. If a server of this program for the same data folder already answers there, it uses that one, so the page files and routes are then that server's. It listens on both addresses `localhost` stands for, 127.0.0.1 and [::1], so that nothing else can answer the page's address, and goes on with the first alone only where there is no IPv6. If another program holds the port on either, or an AI-Screenshot-Companion with another data folder (such as another Windows user's), it says so; `open` says the same, and `status` and `close` add it to "AI-Screenshot-Companion is not open".
- One instance for each data folder and port. A second start (`AI-Screenshot-Companion.exe --sketch ID`) hands its sketch to the first, which comes to the front.
- The window also listens on a port of its own, written to `app-<port>.json`, for the open and close commands.
- The window never leaves its page: every navigation of the main frame elsewhere is cancelled, a web link then opening in the browser. The page also refuses drops other than files, except text into a text field.
- The X saves first. If saving fails, the window stays open and says why. Closing or changing sketch waits for a running send, so its sent marks are saved, and fails the same way after 15 seconds.
- The window starts at 80% of the screen (at least 380x500), remembers where it was, and comes back on screen if that monitor is gone.
- Copy and Export PNG work in the window. Reading the clipboard is allowed for its own address only.
- A render's programs run without a console window. A Windows job object holds each with everything it starts, and ends them all when it finishes, is cancelled, times out or the program ends, however it ends. One whose output passes 50 MB is stopped; only the last 64 KB of output is read back.

## Capture
Only in the program's window: a **Capture** button beside Add picture, also inside that dialog. A plain browser has no button.

- **Window:** the open windows with title, program name and a small preview. **Screen:** each monitor, or all of them as one picture (black where there is no monitor). **Area:** a monitor is frozen, the window comes back, and a rectangle is dragged on the frozen picture. A delay of 0, 3 or 5 seconds gives time to open a menu. A window's own menus are separate windows, so Window leaves them out: use Screen or Area.
- The picture becomes a new page in real pixels, named after the window's program and the first free number ("Edge 1"), or "Screen 1", "All screens". The title is shown in the list only: a web page can choose it, so it goes into no page, file or brief. The person can rename the page. Undo or Delete removes it.
- The window is hidden for the capture and always comes back, also after an error. It and the windows of its own process are never listed.
- A window that does not answer an empty message within a second is refused with "That window is not responding". Each capture, and finding the windows, runs on a thread of its own and is given up after 10 seconds. The list's previews are drawn side by side and have 4 seconds together: a slower window has none. Windows are moved with `SWP_ASYNCWINDOWPOS`, so their program is never waited for.
- Left out of the list: minimised, tool, cloaked and untitled windows, and the desktop shell. At most 100 are listed, the front one first.
- A window is asked to draw itself (`PrintWindow` with `PW_RENDERFULLCONTENT`), which works where it is covered. If its contents come out black, or it is drawn for another scaling than its monitor's, it is brought to the front and the screen is copied; if another program's window is still over it, nothing is added. A layered click-through overlay over it counts too, unless it says it is fully transparent; one that does not overlap it never does. If the contents are still black, or the window has asked Windows to keep it out of pictures, nothing is added and the person is told. So a window that really is all black cannot be captured this way.
- Pictures, previews and titles stay in memory. Nothing of them reaches the disk or `app.log` until the person adds the picture, which then is saved with the sketch like any other.
- Capture is a function the window gives its own page (as Browse is). No route and no command takes a picture, and the window offers none of its functions (capture, approval, Browse) when another process serves the page. Each call must also bring a random token that only this process puts into the page it serves, and come while the page is at its address.

An AI can only ask: `--capture "what to capture"` (up to 4, each at most 20000 characters) on `new` and `ask`. With no `--screen` or `--image` the sketch then starts with no page. Above the canvas each request shows as "Your AI asks for a capture: ..." with a button that opens the capture dialog. The person picks, may draw, and presses Send as usual.

## Project folder
Optional. Settings (top bar, or `ai-screenshot-companion-cli settings --project`) holds it. Its screens can be added as pictures in one of two ways; without a project, pictures come from capture, files, the clipboard and blank pages.

- **`companion-screens.json`** in the folder, for any program. It comes first if the folder is also a Godot project.
- **Godot:** `project.godot` and a `tools/screenshots.gd` with a `SCREENS` array, read from the project when used. The settings also hold the Godot program, whose field shows only for a Godot project; Godot is the setting, else the `GODOT` variable, else `godot` on PATH.

### companion-screens.json
```json
{"screens": ["home", "settings-page"],
 "command": ["node", "tools/shot.js", "{name}", "{out}", "{width}", "{height}"],
 "seconds": 60}
```
Examples are in `docs/examples/`. It is checked strictly: at most 256 KB, a JSON object (a byte order mark is allowed) with these keys only.

- `screens`: 1 to 500 different names of letters, digits, `_` and `-`, at most 60 characters.
- `command`: 1 to 40 texts, each one line of printable characters, at most 2000. The first is the program; the others may use `{name}`, `{out}` (the full path of the PNG to write, in a temporary folder outside the project), `{width}`, `{height}` and `{project}` (the program only `{project}`). Any other `{word}` is refused, and `{out}` must be there.
- `seconds`: 1 to 600 for each screen, 60 if left out.

It is run once for each screen, one after the other, in the project folder, without a console window. A run that ends with anything but 0, takes too long, or leaves no whole PNG of at most 32 MB fails the job with the last lines of its output. A program named without a folder is looked for only in the full-path folders of PATH, never in the current or project folder; one with a folder is taken from the project. The command also runs with `NoDefaultCurrentDirectoryInExePath=1`, so that a batch file's bare `node` is not taken from the project folder. It must be a `.exe`, `.com`, `.bat` or `.cmd`. Nothing goes through a shell, except that Windows runs a `.bat` or `.cmd` (such as `npx`) with `cmd.exe`: every part is then quoted, and the run is refused if any part, the program's path included, holds one of `& | < > ^ % ! " ( )` or a line break. A temporary folder or user name with such a character therefore cannot use a batch file.

### Approval
The command is someone else's choice of what runs on this computer, so before it first runs the window shows the project folder, how many arguments there are and the exact command, and asks "Run this command to make the pictures?". A long command scrolls inside the dialog, starting at its top, and "Run this command" works only once its end has been in sight. Only that click approves, through the window's bridge; no route, setting or command can. It is stored in `approvals.json` with the folder's path and the command. A changed command, or another folder, asks again. Without approval everything that would render refuses (also `new` and `ask` with `--screen`, and `--project`) and says to approve it in the window: choose the folder in Settings, then add a screen.

It does **not** protect against:
- changes to the scripts and programs the command runs, or to what `npx` and the like find: only the command's text and folder are compared, so approving means trusting that folder;
- programs that already run as the user, which can edit `approvals.json`, click in the window, or capture and run things themselves. That includes an AI agent with a shell or control of the screen;
- the Godot way, which asks nothing: it runs the project's `tools/screenshots.gd` with the Godot program in the settings.

## Sizes and scaling
The interface grows with the window: factor = (smaller of width/1600 and height/900) to the power 0.75, kept between 1 and 2.5, in CSS pixels, times the "Interface" setting in the status bar (80 to 200%; Ctrl+plus, Ctrl+minus, Ctrl+0 for 100%). Sizes in `style.css` are rem. The canvas is drawn at device pixels.

Screenshots can be 1280x720, 1920x1080, 2560x1440 or 3840x2160 (Add picture, or `--size`). Pen, shape, text and pin sizes are chosen as for a 720p page and multiplied by page height / 720 (at least 1) when the object is made.

Moving or resizing an object the eraser has cut turns it into a picture of what is left.

## Pins
With the pin tool a click places a numbered pin; press and drag puts the number at the press and the arrow's tip where the button is let go (under 8 screen pixels counts as a click; Shift snaps to 45 degrees, Esc cancels). With Select, the number, line or head picks the pin and dragging moves all of it; its handles move the tip and the number on their own. A plain pin has one handle that pulls out an arrow, and a tip dropped back on the number makes it plain again. Rotate and flip keep the pins no eraser has touched as pins, above the picture the rest of their layer becomes.

## Narrow windows
Widths here are divided by the interface factor, so a larger interface switches layout sooner. Below 900px the side panel starts closed, opens over the canvas, and a Send button in the top bar opens it at Send. What is remembered about the panel is the wide layout's choice. Below 600px the top bar, color row and status bar wrap, the review strip stays one row until opened (without Rename and Delete while closed; opened, its buttons go on a row below), and the pointer and selection readouts are hidden.

## Commands
Installed: `"%LOCALAPPDATA%\Programs\AI-Screenshot-Companion\ai-screenshot-companion-cli.exe" ...` (messages give this full path, as it is not on PATH). From source: `python companion.py ...`, where `open` runs `app.py` with `build/venv`.

| Command | Does |
|---|---|
| `ask --title T --question Q [--choice C]... [--screen NAME [--note TEXT]]... [--image PATH [--note TEXT]]... [--capture TEXT]... [--size WxH] [--project PATH]` | Makes a sketch with one page per picture (one blank 1280x720 page if none), and prints its ID and its page address |
| `new --title T [--screen NAME [--note TEXT]]... [--image PATH [--note TEXT]]... [--capture TEXT]... [--size WxH] [--project PATH]` | The same, without a question |
| `wait --label L [--sketch ID] [--minutes N]` | Listens until a sketch is sent to it, prints its `brief.md` and exits 0. Exits 3 after N minutes, default 240. Exits 4, printing "AI-Screenshot-Companion was closed for an update", if `shutdown` removes its listener file. With `--sketch` it takes only that sketch |
| `open [ID]` | Starts the AI-Screenshot-Companion.exe beside it, or switches the open one to that sketch after saving. Returns when it is ready |
| `close` | Saves and closes the window. Fails, leaving it open, if it cannot save |
| `status` | Whether the window is open, and on which sketch |
| `list` | Sketches, newest first, with unread sends marked |
| `read ID` | Prints the latest `brief.md` of that sketch and marks it read |
| `settings [--project PATH] [--godot PATH]` | Shows the data folder and settings, after setting those given. `--project=` clears one |
| `shutdown [--check]` | For the installer and uninstaller. `--check` closes nothing and prints `In use` or `Not in use`. Without it: Saves and closes every window (failing, and leaving all as it is, if one cannot save), then ends every `wait`. Returns once they and the program's other processes are gone, after about 10 s at most, else fails naming what still runs. Never kills anything |
| `move-data` | For Setup: the rename under Moving from Sketch. Exits 0 when done or not needed, 23 if both folders exist, 1 if it cannot rename or only `SKETCH_HOME` is set |
| `remove-data --yes` | Moves what the program made in the data folder (the items listed under Files on disk) to the Recycle Bin, then removes the folder if it is empty. Other items stay and are named; so is a link standing where an item would be |

`--project` draws screens from that project for this command only. Pages are made in the order the `--screen` and `--image` options are given. `--note` after one of them is the starting note of that picture. The page address answers only while the program or `server.py` runs; `open ID` is the usual way.

`open`, `close` and `status` use `PORT`, as the window does.

A send goes only to the listener it names, so two sessions never both act on it. Sends with no listener stay unread until `read`.

`remove-data` removes nothing if the window is open, if the data folder is a drive root, is or holds the home or Documents folder, or is a link or junction, if something holds an item open, or if the Recycle Bin would not take the items (not a local disk, turned off, too small, a path of 260 characters or more). Where Windows does not say how much the bin holds, more than 5% of the drive is refused. It never follows links and never deletes for good: the Windows shell is stopped before any item it does not mean to recycle. To see that an item is free it is renamed to `<name>.sketch-probe` and back; if it cannot be given its name back the error says where it is, and the next start puts a leftover one back.

## Stopping the server
On Ctrl+C or SIGTERM it kills a running render and deletes its temporary folders. A forced kill (any kill from another program on Windows) skips that, so at startup it removes `sketch-shot-*` temporary folders older than an hour.

## Request safety
Listens on 127.0.0.1 and [::1] only (the window's control port on 127.0.0.1 only). Refuses any request whose `Host` is not `127.0.0.1:<port>`, `localhost:<port>` or `[::1]:<port>`, and any POST or PUT whose `Origin` is something else or whose `Content-Type` is not the one the route expects. JSON bodies are limited to 32 MB. Screen names are checked against the project's list before anything is started, and never go through a shell (see Project folder for batch files).

The settings name a program and a project that rendering runs. Web pages cannot change them (the checks above), but any program on this computer that can reach the port can, as it can use every route. It cannot approve a project's command or take a picture.
