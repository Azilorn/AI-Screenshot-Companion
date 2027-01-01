# AI-Screenshot-Companion: design

The technical contract. AI-Screenshot-Companion is a Windows program for drawing on screenshots and passing the result to an AI agent, which can also open it to ask a question that is easier to answer by drawing. One saved drawing is called "a sketch", and is one `.sketch` file. It works with any program: the window captures windows and screens. What is sent goes to whichever AI the person uses.

AI-Screenshot-Companion.exe shows a local page in its own window. The page is Python standard library and plain JavaScript, so from source `python server.py` also serves it to a browser; only building the program needs packages (`requirements.txt`). The page loads nothing from the internet.

| File | Holds |
|---|---|
| `store.py` | Sketch files and the data folder: the only code that reads or writes them |
| `server.py` | Web server on 127.0.0.1 and [::1], port from `PORT`, default 8766. It sends the page's Content-Security-Policy |
| `companion.py` | Commands for the AI and the installer: `ai-screenshot-companion-cli.exe` when installed |
| `index.html`, `style.css`, `app.js` | The page |
| `app.py` | AI-Screenshot-Companion.exe: the window |
| `capture.py` | Pictures of windows and screens, for the window |
| `control.py` | Talking to a running window, for `companion.py` and a second start; shutting down |
| `claude.py` | Claude Code: its settings, its open sessions, and the hook that waits in each one |
| `build.py`, `companion.spec`, `requirements.txt` | Building the programs and the installer |
| `installer.iss` | The installer and uninstaller (Inno Setup 6) |
| `VERSION` | The version, used by the programs and the installer |
| `test_companion.py` | Tests: `python test_companion.py` |
| `make_icon.py`, `companion.ico` | The icon |
| `third-party-licenses.md` (in `docs/`) | Licences of what is in the built program; installed with it |

## Files on disk
Everything the program keeps is in one data folder: `AI-Screenshot-Companion Files` in the user's Documents folder (where Windows says that is, so a redirected or OneDrive folder is followed). On Linux `~/Documents/AI-Screenshot-Companion Files`, or `~/AI-Screenshot-Companion Files` without a Documents folder. `ASC_HOME` names another folder, for tests; it must be a full path. It keeps nothing in AppData, and in the registry only the "Start with Windows" entry the person ticks (below). A data folder that cannot be reached, such as one on a disconnected network, gives a message and the program does not open.

```
AI-Screenshot-Companion Files/
  Sketches/<title>.sketch   the sketches, and nothing else
  Sent/<id>/<n>/            one folder per send: brief.md, send.json, <page>-drawn.png, <page>-original.png
  Unsaved/<id>/<file>       pictures that are in no file (below)
  Old format/<id>/          folders of versions before 2.0.0, once converted
  listeners/<id>.json       sessions waiting for a sketch; touched every second, stale after 5 seconds
  claude/<session>.json     Claude sessions that joined; touched by their waiting hook (below)
  line/<reference>.json     sends to a Claude session that are not yet proven delivered; line.lock beside them
  start/<reference>.json    new Claude sessions asked for from the window (below)
  projects.json             the last 10 folders a new Claude session was started in
  closed.json               when shutdown closed the program to hooks
  known.json                where each sketch was last seen (below); known.lock beside it
  converting.json           how far a conversion is, while one runs
  converted.json            what was converted, and what could not be; convert.lock beside it
  app-<port>.json           the open window's process ID and control port
  window.json               the window's size, position and whether it is maximized
  options.json              the shortcut, and whether the program stays by the clock
  webview/                  the window's browser storage: colors, sizes, panel choice
  app.log                   errors from the window, newest 100 KB at most
```

A `known.json`, `window.json` or `options.json` that does not hold a JSON object counts as empty, and a value of the wrong type as missing.

`known.json` is `{"<id>": {"path", "file", "holds", "request"}}`. `file` is the volume and file index (`st_dev-st_ino`), only on a fixed or removable NTFS or ReFS drive and never an index of 0. `holds` is the ID inside a copy that could not be written and so is known here by another. `request` is a hash of the question and capture requests that `ask` or `new` on this computer made (or that came with a converted folder of this data folder). It is changed under `known.lock`, read again inside the lock, and written in one step. When it cannot be read it is not written. A record that cannot be written is kept while the program runs. A `settings.json` or `approvals.json` left by an earlier version is ignored and left there.

IDs match `^[a-z0-9-]{1,40}$`; image files match `^[0-9a-f]{16}\.(png|jpg|webp)$`, the name being the start of the SHA-256 of the bytes. Anything else is refused. JSON is written to a temporary file, then moved into place.

## Sketch files
A `.sketch` file is a zip holding `sketch.json` (deflated) and `images/<file>` (stored without compression) for the pictures its pages use, and no others.

**Name and title.** The file name is the title. Changing the title in the program renames the file, in the folder it is in. `< > : " / \ | ? *`, control characters and the characters that turn text around become `-`; line breaks and tabs become spaces; trailing dots and spaces go; a reserved name such as `CON` or `lpt1.txt` gets `_` in front; a name is at most 100 characters, fewer in a deep folder, so that the path stays under 260. An empty title is `Untitled sketch`. A name that is taken gets ` (2)`, ` (3)` and so on. A file renamed in Explorer takes the new name as its title. The `id` inside stays, and is what the commands use.

**Finding and copies.** A sketch is found by its ID: at the path in `known.json`. If it is not there, only the very same file (by `file` above) is taken for it, under another name in that folder or in `Sketches\`; without a sure index, as on a network drive or FAT, none is, and the file counts as gone. A copy is never guessed to be the renamed one. A sketch with no record is looked for by ID in `Sketches\`. A file opened from another folder is saved back there. When a file is opened whose ID another existing file already has, the copy gets a new ID, written into it then; the one `known.json` names is the original, else the oldest file. Where the copy cannot be written, the new ID is only noted (`holds`).

**Which file the page has.** `GET` gives `at`, a hash of the path and the file index, and `PUT` sends it back. A save goes only to the same path or the same file; otherwise it is refused with 410.

**Read-only.** A file, or a folder, that cannot be written is found out without making or changing anything, and `GET` says why in `readonly`. It opens to be looked at; the first change shows the banner, which offers **Save mine under a new name**, in `Sketches\`. Sent marks alone do not count as a change. An answer can still be sent; the file then stays unanswered.

**When a save fails**, for any reason, the same banner shows while it is tried again. If the copy cannot be made in `Sketches\` either (disk full, data folder unwritable), the window shows Windows' Save window, and writes the copy where the person chooses, replacing nothing; the window may then be closed.

**Saving.** Every save writes `.sketch-<random>.tmp` beside the file, flushes it to the disk, reads it back with the checks below, compares it with what was meant to be written, then replaces the file in one step (with a rename first if the title changed, undone if the replace fails). A failed save (disk full, read-only, folder gone, a OneDrive or scanner lock) leaves the old file as it was; the window keeps the work, says why and tries again. A save is refused if the revision or the `stamp` (a hash of the stored `sketch.json`) differs from what it was based on, and if the file is gone: nothing changed, moved or deleted outside is overwritten or made again. The window then offers to save under a new name (and, if the file is still there, to load it). It also asks about the file when it gets the focus.

**A new sketch** makes no file until it has a page or a note.

**Size.** `sketch.json` is written compactly, in UTF-8. It may be at most 32 MB and 256 KB, for writing as for reading, which every request of at most 32 MB fits. Larger work is refused before anything is written.

**Unsaved.** An uploaded picture waits in `Unsaved\<id>\` until a save puts it in the file. The picture in the file is preferred, and one from `Unsaved` is used only if it still hashes to its name. A save that takes a picture out of a file first puts it there, so that undo can bring it back; a save with `scrub` does the opposite (see Hide). At the start of the window or server, ones older than 7 days go, as do `.sketch-*.tmp` files older than an hour. The window holds the pictures of the open sketch itself, so it can save them even when the file is gone.

**Files from strangers.** Read with these limits, before anything in them is used: at most 1 GB on disk and unpacked; a list of at most 2000 entries and 512 KB (and no zip64 record); only the names `sketch.json` and `images/<file>`, each once; stored or deflated, not encrypted; `sketch.json` at most 32 MB and 256 KB and a picture at most 32 MB, counted as read, whatever the zip says. A picture must be the kind its name says by its first bytes, hash to its name, and be at most 65535 a side and 200 million pixels. `sketch.json` passes the checks below, and no number in it may be infinite. Nothing is ever unpacked to a path, and nothing in a file is run. A file that fails is called damaged, with the reason, and is not changed; it is left out of `list`.

## Converting from before 2.0.0
Up to 1.3.0 a sketch was a folder, `sketches\<id>\`, holding `sketch.json`, `images\` and `sent\`. The window, the server and the commands `wait`, `list` and `read` convert every such folder, one process at a time. The window does it after it is up, showing "Converting your sketches, 12 of 80"; `open` meanwhile succeeds, and the sketch is shown when that is done. On Windows `sketches` and `Sketches` are one folder; its name's case is changed.

For each folder: the pictures its pages use are read; a `.sketch` file is written with `sketch.json` as it was, named by the title, then read back and compared, every field and every picture byte for byte; `sent\` is copied to `Sent\<id>\`, `send.json` last, each file compared; only then is the folder moved, whole, to `Old format\<id>\`. Nothing is deleted. Pictures no page uses stay in the moved folder only. A folder that fails at any step stays where it is, does not stop the others, and is reported once in the window; it is tried again at every start. Cut off at any point, the next run carries on without making a second file: a file with the same content is taken as done, as is one that `converted.json` says was made from this unchanged folder, though it has been worked on since.

A `brief.md` names its pictures by full path; `wait` and `read` print the current ones.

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
- `title` is what the file was called at its last save; the file name counts.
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
  - `{"type": "pin", "color", "size", "x", "y", "number"}`, `x`, `y` being the number. May add `"x2", "y2"`: the tip of a dotted arrow from the number to the spot it is about, drawn when the tip is more than 0.75 of the size from the number's centre. Without them it is a plain pin. May add `"text"`: one line of at most 500 characters, never drawn on the picture. Files of 2.0 have none and open unchanged; 2.0 opens a newer file without the texts. A pin may end in a box or a circle: `"shape"` is `box` or `ellipse`, `"w", "h"` its sides, and `x2, y2` then the shape's center, at any distance from the number. 2.1 leaves the three keys out without a notice and shows an arrow to the center; saved there, the shape is gone
  - `{"type": "image", "image", "x", "y", "width", "height"}`: a picture pasted into a layer. The paint bucket and moved selections are saved as these too
- The server checks the outer shape, every field named here, IDs, image names (also of picture objects), `note` (text, at most 20000 characters), `tick` and `sent`, and that each object is a JSON object. When a sketch is loaded it also checks every field of every object: types, finite numbers, ranges (coordinates to a million, sizes to 10000) and colors as `#rrggbb`. What is wrong is repaired (a color becomes the default, a number is brought into range) or the object is left out, and `GET` says so in `repaired`; the file changes only at the next save.

## Routes
All bodies and answers are JSON unless noted. Errors are `{"error": "..."}` with a 4xx or 5xx status.

| Route | Does |
|---|---|
| `GET /`, `/app.js`, `/style.css` | The page. `/?sketch=<id>` opens that sketch |
| `POST /api/sketches` `{}` | An ID for a new sketch, `{"id", "revision": 0}`; no file yet |
| `GET /api/sketches/<id>` | sketch.json, with `title` from the file name, its `stamp`, `at`, `readonly` (why it cannot be written, or null) and `repaired` (what was wrong in it, or null). 404 if there never was one, 410 if it was moved, deleted, replaced or damaged, 503 if it cannot be read just now |
| `GET /api/sketches/<id>/state` | `{"title", "stamp", "at"}`, with the same errors |
| `PUT /api/sketches/<id>` | Replaces title, notes and pages. Body has the `revision` and `stamp` it was based on, `at` (which file it opened) and `named`, the title the page was last told: the file is renamed only if `title` differs from both that and the file name. `revision` 0 makes the file, once there is a page or a note. 409 if the revision or stamp is old, 410 as above, 507 if it cannot be written. Answers `{"revision", "updated", "title", "stamp", "at"}` |
| `POST /api/sketches/<id>/images` | Body is the picture itself (`image/png`, `image/jpeg`, `image/webp`; at most 32 MB, type checked from its first bytes): `{"image": "<file>"}` |
| `GET /api/sketches/<id>/images/<file>` | The picture |
| `GET /api/sketches/<id>/sent/<page>` | `{"sends": [1, 3]}`: the sends that still hold pictures of that page |
| `POST /api/sketches/<id>/sent/<page>/remove` `{}` | Removes those pictures from `Sent\<id>\`: the drawn picture, the original and the close-ups `send.json` names for the page, if they are plain files in the send's folder. Each `brief.md` says they were removed, and `send.json` gets `"removed": true` for the page. Notes and numbers' texts stay. `{"sends": [...]}` it changed |
| `GET /api/converting` | `{"converting": {"done", "total"}}`, or null when nothing is being converted |
| `GET /api/notices` | `{"notices": [...]}`: folders that could not be converted and have not been said |
| `POST /api/notices` `{}` | They have been said |
| `GET /api/listeners` | `{"listeners": [{"id", "label", "sketch"}]}`: live `wait` listeners. No route lists Claude sessions or their sends: only the window's bridge does (below) |
| `POST /api/sketches/<id>/send` | See below |
| `GET /api/app` | `{"app": "ai-screenshot-companion", "pid", "data", "window"}`, `data` being a hash of the data folder's path; on the window's control port also `"ready"`, `"sketch"` and `"hidden"` |
| `POST /api/app/open` `{"sketch": "<id>" or null}` | Window only (409 otherwise): saves, switches to that sketch if given, comes to the front |
| `POST /api/app/close` `{}` | Window only: saves, then does what closing the window does: `{"hidden": true}` where the program stays by the clock, else it ends, `{"closing": true}`. An error and the window open if it cannot save |
| `POST /api/app/quit` `{}` | Window only: saves, then ends the program, for `shutdown`. An error, and the window shown, if it cannot save |

### Sending
```json
{"target": "new", "listener": "<id> or null", "session": "<Claude session> or null", "choice": "text or null", "notes": "...",
 "pages": [{"id": "p1", "name": "shop", "note": "...", "marked": true, "drawn": "<file>", "original": "<file> or null", "layers": ["Drawing"],
            "pins": [{"number": 1, "x": 100, "y": 80, "x2": 300, "y2": 200, "text": "label these bars"}]}]}
```
A page may add `"closeups": [{"image": "<file>", "numbers": [1, 3], "around": [left, top, right, bottom]}]`, at most 12, and `"no_closeup": [5]` (below). Each picture is uploaded and checked like the others, is copied to `<page>-closeup-<n>.png`, and is named in `brief.md` under every number it is for:

```
- 1: label these bars. Points to (300, 200), number at (100, 80)
  Close-up: C:\...\Sent\<id>\1\shop-closeup-1.png
  Shows: (20, 0) to (580, 420) of the picture, at full size
```

`target` is `new` (start a new session) or `this` (carry on in the listening session). The page uploads any picture the sketch does not have yet and the flattened pictures first, through the images route. The server makes the next `Sent\<id>\<n>\`, copies the pictures in, writes `brief.md`, then writes `send.json` last. It answers `{"send": 1, "delivered": true, "queued": false, "start": null, "revision": 4, "answered_now": false, "stamp": "...", "at": "...", "paste": "..."}`.

A send with a `session` is taken only from the window's bridge (`claude_send`); the route answers 403 to one. It has `target` `this` and no `listener`, and is refused unless that session is open and has joined. Its `send.json` also has `session` and `ref`, a random reference. Its place in the line is written before `send.json`, with what that will say, so that a crash between the two loses nothing: the next look at the line writes `send.json` if it is still missing after 10 seconds. It is answered at once with `queued`.

A send to a new Claude session is taken only from the bridge too (`claude_start`, below); nothing in the body of the route can ask for one. It has `target` `this`, as the session that reads the brief is the new one, no `listener` and no `session`. Its `send.json` also has `start`, its reference.

- `delivered`: the listener read the send. The server waits up to 3 seconds for that when the named listener looks live, because one that was just killed still does. If false, the send is saved and unread, and the page shows the paste line. A listener that is slower can still read it later.
- `answered_now`: this send marked the question answered, which raised `revision`. The page takes over the new revision and stamp only then, and only if it is one above its own; otherwise another tab has saved, and the next save must be refused rather than overwrite that work.
- `paste`: one line for a new session of any agent that can read files: the absolute path of `brief.md`, and to read it and the pictures beside it. The paths of the pictures in an old `brief.md` are corrected when `wait` or `read` prints it, so they survive a renamed data folder; the file is not changed.

**What is sent of a page** is its drawn picture, its original and its close-ups. The original is the Screenshot layer's picture as stored, unless that layer has erasers or its picture is larger than the page: then it is the layer as it shows (on white, without numbers), cut to the page. A hidden Screenshot layer gives no original.

**Canvas.** Making it smaller cuts every layer's own picture to the new size; Undo brings it back.

A page's `pins` lists its numbered pins in picture pixels, sorted by number: `x`, `y` where the number is, `x2`, `y2` where its arrow points, only with an arrow; for a box or circle, `shape` and `around`, `[left, top, right, bottom]`, in their place; and `text`, only if it has one. The page takes them from the snapshot it sends: pins on visible layers of which at least a quarter of the number is on the picture and not erased. A pin that has become a picture (one without text, moved after the eraser cut it, or lifted as part of an area) is not listed. The server takes at most 200 a page, whole numbers no further than 100000 from 0; `pins` may be left out.

A page's `marked` is true if a visible layer has objects, or a visible layer other than the Screenshot one has a picture; it is taken as true if left out. `note` may be left out or empty. `id` may be left out; it says which screenshot of the sketch this is, and the name is used otherwise. `pages` holds only the screenshots being sent, in the order of the strip: one for Send this one, every ticked one for Send ticked. It may be empty only for a sketch with a question. `notes` goes with every send.

An unmarked page with an original needs no `drawn` (`null`), and any given is dropped.

A question or capture request that `ask` or `new` on this computer did not make is marked "This request came with the file", and is never called yours.

`brief.md` holds the title, target, question and choice if any, then a numbered section for each screenshot (`## 1 of 3: shop`). A screenshot that answers a capture request starts with `Answers your capture request:` and the request, quoted; the server reads which from the saved sketch. Each section has its note directly above the absolute paths of its pictures and its layer names, then the overall note. A screenshot with pins also has, directly above the note: Invisible and direction-changing characters (Unicode category Cf) are removed from everything in `brief.md`, and so from the message, except the zero-width joiner and non-joiner that emoji and some scripts need; the tag block (U+E0000 to U+E007F) is always removed.

```
Picture size: 1280x720
Numbers:
- 1: label these bars. Points to (300, 200), number at (100, 80)
- 4: too crowded. Box around (300, 200) to (420, 260), number at (100, 80)
- 5: (no text) circle around (10, 10) to (60, 60), number at (90, 40)
- 2: make this bigger. At (500, 40)
- 3: (no text) at (640, 90)
```
A number's text is put on its own line after `- <number>: `, with every line break and run of spaces as one space, so that nothing in it can look like a heading or another row.
 A screenshot without a note says "No note". Every line of the notes and the question is quoted with `> `; the title, page names, layer names, question and choice are each kept to one line. So nothing written can look like a heading or another screenshot's section. Screenshots that share a name are followed by their place, as in `shop (number 3 in the strip)`. If the sketch has screenshots that were not sent, one line names them. An unmarked page says "No drawing on this page" and lists only its original, or its drawn picture if there is no original.

"Send to" is one list, in this order: `wait` sessions waiting for this sketch in particular, Claude sessions, other `wait` sessions, **New Claude session** (only in the window, and only where Claude Code for the terminal is found or `claude:` links have a program) and **New session (line to paste)**. One that waits for this very sketch is chosen unless another is picked by hand. A choice made by hand stays: after a send, for other sketches and after a restart (localStorage `sendTo`; a `wait` session is known again by its label). Without one it is a new session, or the waiting session if the sketch has a question; "a new session", and what 2.1 stored for it (`new`), is New Claude session where `claude:` links have a program, or where it starts by itself and a project is set, else the line to paste. If the chosen session has closed, or has not joined, the list says so and both Send buttons are off: nothing else is picked in its place. A send to "New session (line to paste)" is passed on by a `wait` session if there is one, else it is only saved, with the line to paste. A `wait` session takes no sends to New Claude session.

After **Send this one**, the next page in the strip that is unsent or edited since opens; at the last one it stays. New, Open and Load the newer one are disabled while a send runs. The question counts as answered whenever `answered_now` is true, whether or not the revision is taken over.

## Hide
A tool (**R**): the person drags a rectangle, and a solid dark block takes the place of those pixels in **every picture of the page**: the screenshot, pasted pictures, filled areas, and those of hidden and locked layers. Each gets a new picture, so a picture that another page also uses stays as it is there (the page says so). The new pictures also lose, for good, what erasers of their layer cover (so what was moved or cut away too) and what lies outside the page; a layer's own picture is cut to the page's size. This is done to every picture of the page, wherever the rectangle is. Strokes, shapes, texts and numbers are not changed. A picture drawn scaled or between pixels is painted a little beyond the rectangle, as its neighbours mix into it. Rotating, resizing and cropping afterwards keep the block, as it is part of the picture. The area copied on the page is forgotten; what is already on Windows' clipboard is not.

- Nothing is hidden while a picture of the page is not loaded, or while a send runs, also when the button is let go after one started.
- A send is followed by another save, so that a Redo made while it ran leaves nothing in `Unsaved\`. A Redo that hides again offers to remove sent pictures as Hide does.
- **Undo** brings it back while the sketch is open. The page keeps the old pictures in memory only.
- From then on, until the sketch is closed, every save is sent with `"scrub": true`: the server keeps no copy of a picture that leaves the file and empties `Unsaved\<id>\`, also of the flattened pictures earlier sends uploaded. The page uploads again what undo brings back. While a send is uploading, a save does not scrub.
- A save that fails, or is refused because the sketch was changed elsewhere, says that what was hidden is still in the file.
- Before each send the page asks whether the file is still as it last saved it, so that a tab that did not hide cannot send what another one hid.
- Closing the sketch (another sketch, New, or the window closing to the clock) makes it final: the page lets go of the old pictures and its undo history. The window also deletes the web view's `blob_storage` and `Cache` folders before it opens and after it closes.
- If the page was sent before, the page says so and offers to remove its pictures from `Sent` (the routes above), those of this sketch's sends only. What an AI has already seen cannot be taken back.
- Not reached: copies of the `.sketch` file made elsewhere, `Old format\` of a converted sketch, and what Windows or a sync program keeps of earlier file versions.

## Close-ups
Made by the page when it sends, while **Options > Add close-ups** is ticked (localStorage `closeups`, on at first), for a page likely to be shrunk on the AI's side: longest side over 1568 pixels, or over 1568 patches of 28 x 28. So 1280 x 720 gets none and 1920 x 1080 does.

- One for each listed number: 560 x 420 around the arrow's tip (the number itself without an arrow), or the whole box or circle with 40 pixels around it, never smaller than 560 x 420; moved to stay on the page. A box or circle larger than 1120 x 840 gets none.
- Two that overlap by more than half of the smaller share one, around both, while that is at most 1200 x 920. At most 12 on a page. `brief.md` says which numbers got none.
- Cut at real size from the page as it is drawn, without the numbers: strokes, shapes and texts are on it, so it never shows more than the drawn picture, except what a number itself covers. A page without a picture gets none.
- `around` is in the same pixels as the numbers. The send line counts them: "1 screenshot, 3 close-ups".

## Review strip
Above the canvas, below the question and above the color row, in place of page tabs. It is how several screenshots are marked up and sent together. At its right end are + (blank page), Rename, Delete and Page....

- **Collapsed:** one row of page names, scrolling sideways. Each has its tick box and small signs for drawn on, has a note, and sent or edited since.
- **Expanded:** the same row as preview cards: a live thumbnail of the flattened page (visible layers with their opacity), the name, the signs, the tick box and the first two lines of the note. The bottom edge drags to resize it (or arrow keys, with the edge focused), up to 45% of the space. Whether it is open, and its height, are remembered in localStorage; below 600px it starts closed, and what is remembered is the wider layout's choice.
- The signs are a pencil (drawn on), three lines (has a note), a tick (sent) and a turning arrow (edited since). A page sent to a Claude session also says how far that send got: "Waiting for its turn", "Sent", "Delivered", "Waiting in Claude", "Not delivered", "Waiting for you" (a day old) or "Cancelled"; a page sent to a new Claude session says "Press Enter in Claude", "Opened in Claude", "Starting", "Slow to start", "Opened", "Not started", "Window closed", "Saved" or "Started". The same, in full, is by the Send buttons.
- Clicking a name or card opens that page on the canvas with its own zoom, scroll, layer and note, as it was left (not kept across a reload). Press and drag one to change the order, which undo reverses: a line shows where it will land, the row scrolls near its ends and Esc cancels. Rows in the layers list are reordered the same way. A finger or pen that scrolls the row does not reorder it. Page Up and Page Down go to the previous and next. The open page's card is scrolled into view when the strip or window is resized and after reordering. Undo or redo that lands on another page shows it as it was left, with no area or selection.
- The side panel has "Numbers on <page>" (while the page has one, see Pins), under it "Note for <page>" and, under it, "Overall note". **Send this one** sends the open page, **Send ticked (n)** the ticked ones; the second is disabled at none. While a question is open they read **Answer with this one** and **Answer with ticked (n)**, and with nothing ticked the second reads **Send answer** and sends no pages, which needs a choice or an overall note.

## Claude sessions
The person can send to a Claude Code session they already have open, again and again. It takes hooks in Claude's settings, which only the window adds.

**Settings.** `settings.json` in `CLAUDE_CONFIG_DIR`, else `~/.claude`. Connect adds, under `hooks`, an entry of `type` `command` with `command` and `args` (`ai-screenshot-companion-cli.exe`, `["--version", "claude-hook"]`) to `SessionStart` and `Stop` with `"asyncRewake": true` and `"timeout"` 14 days (Claude ends such a hook at its timeout), to `SessionEnd` with `"timeout": 10`, and to `UserPromptSubmit`, not asynchronous, with `"timeout": 5`. `args` needs Claude Code 2.1.139 or later. `--version` is first for 2.0.0: put back over a connected program, it prints its version and exits 0, where an unknown command would be exit 2 and wake every session at every turn. This program starts the hook before reading its arguments, and with no arguments at all prints to stderr and exits 0. Disconnect takes out our entries and the containers that leaves empty. The whole file is written again: everything else keeps its value and order, and the indent, line ends, byte order mark and last newline stay. The first change to an existing file keeps a copy, `settings.json.before-ai-screenshot-companion`, which holds whatever the file held. The write is atomic, and is refused, with nothing changed, if the file is not plain JSON (comments, a name twice), is not laid out as settings are, is read-only or a link, or has changed since it was shown or read. A file that holds entries of ours which Connect would change, such as the three that 2.1 wrote or ones with an old path, is an **old connection**: the button reads **Update Claude connection**, shows the whole addition as Connect does, and offers Disconnect beside it. Nothing changes without that click, and what is there goes on working: sessions join and receive as long as the `SessionStart` and `Stop` entries are as they should be. Ours is one that runs `ai-screenshot-companion-cli.exe` with these arguments, with or without `--version`, wherever it is; the test variant adds `--test`, so neither takes the other's.

**The test variant** never writes the settings unless `CLAUDE_CONFIG_DIR` is set: Connect is off with that reason, and `claude.py` refuses too. Disconnect and uninstall work as ever.

**Connect** and **Disconnect** are a button under "Send to", in the window only: functions of the page's bridge, as capture is. It shows the file and the exact addition first. No route and no command connects, so an AI cannot. Connect is not offered from source, where a `companion.py` that has gone makes Python exit 2. `disconnect` is a command, for the uninstaller. It also clears the line, marking those sends cancelled, and removes the `start` folder, even if the settings cannot be changed.

**Listing and sending** are functions of the same bridge only (`claude_poll`, `claude_send`, `claude_cancel`, `claude_send_again`), each with the window's token. The message a session gets says that the person pressed Send, so no route and no command can send one: in a plain browser "Send to" holds `wait` sessions and "New session (line to paste)". What remains possible: a program running as the same Windows user can write the data folder, and so put a message in the line, or change Claude's settings itself; and one that can drive the mouse and keyboard can press Send. Neither can be stopped by this program.

**The hook** (`claude-hook`, but for prompts, below) reads Claude's JSON from stdin. It does nothing unless a person is in the session: `CLAUDE_CODE_ENTRYPOINT` is `cli` or `claude-desktop`, and for a waiter, `<config>/sessions/<pid>.json` of a running process names the session (looked for up to 5 seconds) with `kind` and `entrypoint`, where there, saying no other. So `claude -p` and the SDK get none. With any doubt: no waiter, exit 0. On `SessionStart` and `Stop` it writes `claude/<session_id>.json`: `{"session", "cwd", "transcript", "claude": <Claude's process>, "born": <when that started>, "waiter": <a new token>, "pid"}`, which takes the place of the session's earlier waiter. Then it looks every half second, touches the file every 2 seconds (untouched for 7, it counts as gone), and ends with exit 0 and nothing printed when another token is there or none (replaced, disconnected, `shutdown`), when its Claude process is gone, or when the program is closed to hooks. On `SessionEnd` it removes the file. It changes to its drive's root, so as not to hold the project's folder. Any failure is exit 0, written to `app.log`, with nothing printed. Wherever an age is compared, a time in the future counts as expired.

**/clear** gives a session a new ID. A `SessionEnd` with `reason` `clear` leaves `claude/<Claude's process>.cleared` (`{"session", "born", "at"}`). A `SessionStart` with `source` `clear` from the same process, by ID and start time, within a minute, moves that session's sends in the line to the new ID and writes `claude/<old>.moved`, which the page follows with its choice (kept 30 days). Nothing is moved on any other ground.

**Delivery.** `line/<reference>.json` is `{"session", "ref", "sketch", "send", "title", "record", "queued", "state", "tries"}`, `state` being `waiting` or `taken`, and once taken also `taken`, `claude`, `born`, `transcript`, `scanned`, and `enqueued` and `limit` where seen. Every change is one atomic write under `line.lock`, which ends with its process. A waiter takes the oldest of its session: it marks it `taken`, writes the message to stderr and exits 2, which wakes the session. Nothing is taken while the session is busy, or while an earlier one is still `taken`, so sends arrive one at a time and in order.

The proof is in the session's transcript file, after where that ended at the first take. Only whole rows that hold the reference are read, and of those only `type`:

- **Delivered:** in a row whose `type` is not `queue-operation`, such as `user`, or `attachment` for a message that came with the person's next prompt. Then `delivered` and `read` are made in its `Sent` folder and it leaves the line. The waiter and the window both look.
- **Held by Claude:** only in `queue-operation` rows. Claude has the message and will give it to the session, so it is never sent again. It shows as "Sent", then, after 30 seconds or at once if a row says `started no turn: hook wake limit reached`, as "Waiting in Claude: type anything in that session and it will read it". Later sends stay in the line behind it. Only if the Claude process that held it ends does it go back to `waiting`.
- **Nowhere** 30 seconds after it was taken: back to `waiting` (`missed` to the page, which says "Claude has not picked this up. Type anything in that session and it will arrive"). The next waiter gives the transcript 3 seconds before it takes it again. After 3 tries it is tried once in 10 minutes, and after 10 not at all. It stays in the line. A send nobody has taken also counts as `missed` after 30 seconds if its session is neither busy nor waited for, unless an earlier one is on its way.
- A row that is not JSON, or has no `type`, proves nothing.

**Waiting sends.** Under the Send buttons, "Waiting to be delivered" lists every send in the line, of all sketches, each with **Cancel**, which takes it out and marks it `cancelled`; what Claude already holds cannot be taken back, and the list says so. Copying a send's line to paste cancels it too, so that it does not arrive twice. One that has waited 24 hours is not sent by itself: it shows **Send again** (which starts its time and tries anew) and Cancel, and holds up nothing behind it. Nothing else leaves the line without proof, unless its `Sent` folder is gone.

**The message** starts by saying that it is not an error, that the person pressed Send, its reference, and to ignore a reference already handled; then `brief.md`; then to look at the pictures. Over 9,000 characters it names `brief.md` in place of holding it.

**Open sessions** listed are the joined ones whose Claude process runs (others' files are removed), and, while the entries that wait are as they should be, those in `<config>/sessions/<pid>.json` that have not joined, greyed: "joins after its next reply". That folder is not documented: `name`, `status` (idle or busy), `cwd`, `kind`, `entrypoint` and `startedAt` are used only where they are there and make sense, else the folder's name and no state. Sessions that are not a person's are left out. Only `<number>.json` files are opened, never a `.key` file.

### New Claude session
With **New Claude session** chosen, **Project**, **Name (optional)** and **Start automatically** show under the list. Send saves the send as always, then starts the session, in one of two ways:

- **Start automatically**, ticked at first where Claude Code for the terminal is found: it starts by itself, in a terminal window of its own.
- Unticked, or not found (then the box is off and says "Needs Claude Code for the terminal"): a link into the Claude app fills in the folder and the message of a new session. The app never sends a link's text: the person presses Enter once. That is not worked around.

Below it, only while ticked: "The session ends when its window is closed." and **Show it in the Claude app**, ticked at first: Claude's Remote Control for that session, with the hint that it can then be seen and steered from other devices and that Anthropic stores its conversation. Both ticks are remembered (localStorage `startAuto`, `startRemote`). While not connected, the line above Send says that each send starts a new session. While the session that was started last may still join (it runs, connected, and its first prompt has not been seen: `unjoined` of `claude_poll`), another Send to a new session first asks "The session just started has not joined yet. Start another?". A key held down on Send presses it once.

**Projects** are the folders of the open and joined sessions, then the last 10 used here (`projects.json`), each once, shown by folder name and told apart by path where two share a name, with the full path as tooltip. Folders that differ only in case or slashes are one, in the spelling of the chosen one; the chosen one is listed, as gone, even when its drive is not there. **Browse...** adds one by the Windows folder window. No project: Send is off and says to choose one. Unticked where no program has `claude:` links: Send is off and says to tick it. A folder that has gone is said so and not sent to. The project stays chosen (localStorage `project`); the name is emptied after a send.

In the window, until the bridge has first said which sessions there are (`claude_poll`, asked as soon as the bridge is there), "Send to" shows "Looking for sessions..." and both Send buttons are off, for at most 10 seconds; then it shows what is known. A page in a browser, which has no token, does not wait.

**The link** is opened by the bridge (`claude_start` from Send, `claude_open` from **Open again** and **Open in the Claude app**), each with the window's token; no route and no command. It is `claude://code/new?folder=<path>&q=<text>`, both values percent-encoded, handed to Windows' own link handling (`ShellExecute`), never a shell. Whether a program has `claude:` links is asked of Windows (`AssocQueryString`). The folder must exist, on a removable, fixed, CD or RAM drive: no network or device path and no relative one, checked before and after it is resolved. The text is short, as the person reads it before Enter: that AI-Screenshot-Companion has marked-up screenshots, to read the full path of `brief.md` and look at the pictures beside it and then do what the notes ask, and `Reference ASC-<16 hex digits>`. It holds nothing from the sketch, neither notes nor title: the person sends it as their own prompt, and a stranger's `.sketch` file could otherwise put words or `@file` into it. A link is under 2,000 characters; where the folder's and `brief.md`'s paths make it longer, nothing is opened, the start is removed and the page says so and offers the line to paste.

`start/<reference>.json` is `{"ref", "sketch", "send", "name", "folder", "seen", "at"}`, written under `line.lock` before `send.json` and so before anything is started or opened, and `used`, with the `session` that took it up, once taken up. A send never exists without it while the page says it was not saved. `seen` says that the connection was of this version then. It counts for 7 days, and older ones are removed. The send is marked `read` from the start, as it is meant for the new session: `list` does not offer it to another AI as unread. Nothing after `send.json` can make the page say it was not sent: a failure to store the recent project or to open the link is not one.

What the page says of a send by link:

| When | It says | Offered |
|---|---|---|
| `delivered` is there | Started | |
| Start there, `seen`, and still connected | Press Enter in the Claude app to start it | **Open again**, the line to paste |
| Start there, otherwise | Opened in the Claude app. Press Enter there if you have not | **Open again**, which asks first, as it could start a second session; the line to paste |
| No start: after 7 days, a Disconnect, or a link too long | Saved. If no session was started, paste the line into one | The line to paste |

If the link cannot be opened the page says why.

**Starting by itself.** Only by the bridge, with the window's token, at the person's click: `claude_start` from Send and `claude_run` from **Try again**. No route and no command.

- **The program** is `claude.exe` only, a real program file: `~/.local/bin/claude.exe`, then the folders of the person's PATH. Only absolute folders of this computer, never the current or the project's folder, never `.cmd`, `.ps1` or `.bat` (their arguments pass through a shell), and never the copy of the Claude desktop app (`WindowsApps`, `AnthropicClaude`, `Claude/claude-code`, its package folder).
- **Arguments**, as a list with no shell: `--name <name>` with a name; `--remote-control <name>` if ticked, and without a name the project folder's short name, as the flag would otherwise take the message for its name; then the message of the link. A name loses any leading `-`. No permission mode, model or other flag: the person's own settings hold.
- **Window:** a new console of its own, asked for minimized and not activated (`SW_SHOWMINNOACTIVE`). Windows gives such a start its old console window also where Windows Terminal is the default terminal, which was seen with the default left to Windows: Terminal takes only starts that are not minimized. It is not ended when this program closes, and outlives it. Its folder is the project, checked as for a link.
- **Environment:** the person's own, as Windows makes it for a program they start (`CreateEnvironmentBlock`), so nothing added by this program or by a Claude session it was opened from is in it: no `CLAUDE*` or `ANTHROPIC*` name of such a session (`CLAUDECODE`, `CLAUDE_CODE_*`, `CLAUDE_PID`, `ANTHROPIC_BASE_URL`, ...), no `ASC_HOME`, `PORT`, PyInstaller's `_PYI*`, `_MEI*`, `TCL_LIBRARY` and `TK_LIBRARY`, or anything else that this process alone has. What the person has set for their account or computer stays, such names included. One exception: `CLAUDE_CONFIG_DIR` is kept as this program has it, as the connection was made there. PyInstaller's DLL folder is not passed on (`SetDllDirectory`).
- **One press starts one process.** The page ignores a second Send for 1.5 seconds after a new session's, the bridge takes one `claude_start` at a time, and a start is run under `line.lock` only while no process runs for it. The start's file is written with `auto`, `remote` and `launched` before the process is made, then `pid` and `born` (when that process began), or `failed`. Nothing is started a second time by itself: after a stop between the two writes it shows, once 15 seconds have passed, as closed, which asks before trying again.
- **This program never answers for the person** and never reads or changes Claude's trust or sign-in.

| When, for a start with `auto` | It says | Offered |
|---|---|---|
| `delivered` is there | Started | **Show window** while its process runs, as it may stand at a permission question |
| Runs, connected when made and still | Starting... | |
| The same after 15 seconds | Taking longer than usual. Claude may be asking something in its window (typical: trust for a folder that is new to it, or signing in). It changes to Started whenever the prompt is seen | **Show window** |
| Runs, not connected | Opened in its own window | **Show window** |
| Could not be started (`failed`, or never got as far as `launched`) | It ended before it started | **Try again**, **Open in the Claude app**, the line to paste |
| Its process has ended and the program could know whether it had started | It ended before it started | The same, and both buttons ask first |
| Its process has ended and the program could not know; or 15 seconds after `launched` there is still no `born` | Its window has closed | The same, and both buttons ask first |

The text after a failure names the buttons that are shown.

**Show window** asks the process for its console's window (`AttachConsole`, `GetConsoleWindow`), restores it and brings it to the front. **Open in the Claude app** is the link; the start is then one by link.

**Send to** changes to the new session once it has joined, and says so, only while New Claude session is still chosen, the same sketch has stayed open and no more than 5 minutes have passed. It is not stored as the person's choice: when that session closes, "Send to" is a new session again. It is found by its reference: the prompt hook writes the session's ID into the start, and `claude_poll` answers it for the reference the page asks about. Never by name or folder.

**A name** is one line of at most 100 characters, control and invisible characters removed. A session that starts by itself is given it at the start, connected or not. By link it needs the connection of this version; without it the field says so and is off, and sending works either way. With no name, Claude makes its own title.

**The prompt hook** is `claude-hook` on `UserPromptSubmit`, which Claude waits for before it takes a prompt. It reads the JSON and looks for the reference's form in `prompt` before anything else is loaded; without one it ends at once. Otherwise, in a person's session (`CLAUDE_CODE_ENTRYPOINT` as above), for a start that exists and is not used, it marks it `used`, notes the session's ID and marks the send `delivered` and `read`, and, if there is a name and `session_title` holds none, prints `{"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "sessionTitle": <name>}}`. In every other case, and on any failure, it prints nothing and exits 0. It never writes the prompt or any part of it anywhere, `app.log` included, and waits at most a second for `line.lock`. One reference names one session, once.

**Going back.** 2.1 runs the new entry as its own hook, which does nothing on that event and prints nothing. 2.0 prints its version, so while it is installed over a connected program each prompt in Claude gets the line `2.0.0` added to its context: its argument parser offers no silent exit 0, and any other answer would show an error or block the prompt. Neither knows the entry, so their Disconnect and uninstaller leave it; a program that is gone then gives a hook error at each prompt until the entry is deleted. Disconnect before going back.

## Installing
`dist/AI-Screenshot-Companion-Setup.exe` installs for the current user, without elevation, to `%LOCALAPPDATA%\Programs\AI-Screenshot-Companion` (there is no folder page): `AI-Screenshot-Companion.exe`, `ai-screenshot-companion-cli.exe`, their shared `_internal` and `third-party-licenses.md`. It adds a Start menu entry, registers `.sketch` files for this user (below), an optional desktop shortcut (ticked at first, remembered on update) and offers to open the program. 64-bit Windows 10 or 11. It needs the WebView2 Runtime, which Windows 11 has; if it is missing Setup says where to get it and downloads nothing.

Installing again updates in place. If the program is open or a session is waiting, Setup first says that it will be saved and closed; Cancel stops the update and closes nothing. A silent install takes OK. Setup then runs the installed `ai-screenshot-companion-cli.exe shutdown` and stops if that fails, then replaces `_internal`. Once the files are in place it runs `shutdown --done`, and connected Claude sessions join again by themselves at their next reply. A program that was waiting by the clock (as `status` says) is started there again, with `--background`, after an interactive or silent update, and Setup then does not offer to open it; one that was open or not running is left as before. It asks before putting an older version over a newer one. A silent install (`/VERYSILENT /SUPPRESSMSGBOXES`) refuses to go back a version.

Uninstall from Settings > Apps. A window asks to confirm, with an unticked box to also move the sketches, sent pictures and converted folders to the Recycle Bin (`remove-data --yes`). Sketches saved in other folders are never touched. Cancel only reads the folder's path (`folder`), to show it: the program stays open and sessions keep waiting. After Uninstall it runs `shutdown`, and stops with nothing removed if that fails. Then it runs `disconnect`, silent uninstall included (if that cannot change the settings, or the installed program cannot be started, it says which entries stay and how to delete them), and `shutdown` once more; only then are the data (if ticked) and the program removed. It removes the program folder, shortcuts, what it registered for `.sketch` and the "Start with Windows" entry, nothing else. A silent uninstall never deletes data. Settings > Apps runs `unins000.exe /SILENT /ASK`; Setup writes that so that the program's window is the only question, and `unins000.exe` started by hand starts itself again that way.

**.sketch files.** Under `HKCU\Software\Classes`: the type `AI-Screenshot-Companion.sketch` (the program's icon; opens `AI-Screenshot-Companion.exe "%1"`), listed under `.sketch\OpenWithProgids`. It is made the default of `.sketch` only if no program has that extension (no default in `HKCR\.sketch`, and no choice of the person's for another); if one does, ours is only under "Open with". The uninstaller removes our type and our entry, and the default only if it is still ours.

**A broken install** (one whose `ai-screenshot-companion-cli.exe --version` does not run, as after an update that was cut off) is not asked to shut down: Setup repairs it and the uninstaller removes it. A file that is still in use is then left to Inno to report. The uninstaller cannot move the data in this case; the box is greyed and the data stays.

## Building
```
python build.py [--no-installer] [--test]
```
It makes `build/venv` from `requirements.txt` if missing, builds `dist/AI-Screenshot-Companion/` with PyInstaller, then `dist/AI-Screenshot-Companion-Setup.exe` and `dist/SHA256SUMS.txt` with Inno Setup (`build/inno/ISCC.exe`, or `iscc` on PATH). Raise `VERSION` for a release. `--test` builds `dist/AI-Screenshot-Companion-Setup-Test.exe` from a program of its own in `dist/AI-Screenshot-Companion-Test/`, which installs as "AI-Screenshot-Companion Test" beside the real one. Built in, it keeps its data in `Documents\AI-Screenshot-Companion Test Files`, uses port 8797, with a `.sketch` type of its own name. Try it with `/DIR=` and `ASC_HOME` set.

## The window
- It serves the page on port 8766 (or `PORT`) and shows `http://localhost:<port>/`. If a server of this program for the same data folder already answers there, it uses that one, so the page files and routes are then that server's. It listens on both addresses `localhost` stands for, 127.0.0.1 and [::1], so that nothing else can answer the page's address, and goes on with the first alone only where there is no IPv6. If another program holds the port on either, or an AI-Screenshot-Companion with another data folder (such as another Windows user's), it says so; `open` says the same, and `status` and `close` add it to "AI-Screenshot-Companion is not open".
- One instance for each data folder and port. A second start (`AI-Screenshot-Companion.exe "file.sketch"`, as from a double-click, or `--sketch ID`) hands its sketch to the first, which saves what it has, opens it and comes to the front.
- **Open** shows the Windows Open window (through the bridge), starting in `Sketches\` and showing `*.sketch`; a file from any folder can be chosen, and the open sketch is saved first. A plain browser has no Open button.
- **Add scene** offers Open file (the Windows picker, several pictures at once), Capture (in the window only) and Blank page; a picture can also be pasted or dragged in.
- The window also listens on a port of its own, written to `app-<port>.json`, for the open and close commands.
- The page's Content-Security-Policy allows only what was served to it, and `data:` and `blob:` pictures. pywebview's own scripts still run.
- The window never leaves its page: every navigation of the main frame elsewhere is cancelled, a web link then opening in the browser. The page also refuses drops other than files, except text into a text field.
- The X saves first, then hides the window to the clock (below) or, with that off, ends the program. If saving fails, the window stays open and says why, with the banner that saves a copy. Closing or changing sketch waits for a running send, so its sent marks are saved, and fails the same way after 15 seconds.
- The window starts at 80% of the screen (at least 380x500), remembers where it was, and comes back on screen if that monitor is gone.
- Copy and Export PNG work in the window. Reading the clipboard is allowed for its own address only.
## Capture
Only in the program's window: a **Capture** button beside Add scene, also inside that dialog. A plain browser has no button.

- **Window:** the open windows with title, program name and a small preview. **Screen:** each monitor, or all of them as one picture (black where there is no monitor). **Area:** a monitor is frozen, the window comes back, and a rectangle is dragged on the frozen picture. A delay of 0, 3 or 5 seconds gives time to open a menu. A window's own menus are separate windows, so Window leaves them out: use Screen or Area.
- The picture becomes a new page in real pixels, named after the window's program and the first free number ("Edge 1"), or "Screen 1", "All screens". The title is shown in the list only: a web page can choose it, so it goes into no page, file or brief. The person can rename the page. Undo or Delete removes it.
- The window is hidden for the capture and always comes back, also after an error. It and the windows of its own process are never listed.
- A window that does not answer an empty message within a second is refused with "That window is not responding". Each capture, and finding the windows, runs on a thread of its own and is given up after 10 seconds. The list's previews are drawn side by side and have 4 seconds together: a slower window has none. Windows are moved with `SWP_ASYNCWINDOWPOS`, so their program is never waited for.
- Left out of the list: minimised, tool, cloaked and untitled windows, and the desktop shell. At most 100 are listed, the front one first.
- A window is asked to draw itself (`PrintWindow` with `PW_RENDERFULLCONTENT`), which works where it is covered. If its contents come out black, or it is drawn for another scaling than its monitor's, it is brought to the front and the screen is copied; if another program's window is still over it, nothing is added. A layered click-through overlay over it counts too, unless it says it is fully transparent; one that does not overlap it never does. If the contents are still black, or the window has asked Windows to keep it out of pictures, nothing is added and the person is told. So a window that really is all black cannot be captured this way.
- Pictures, previews and titles stay in memory. Nothing of them reaches the disk or `app.log` until the person adds the picture, which then is saved with the sketch like any other.
- The shortcut (below) captures too, from any program.
- Capture is a function the window gives its own page (as Open is). No route and no command takes a picture or names a file to open, and the window offers none of its functions (capture, Open, Connect) when another process serves the page. Each call must also bring a random token that only this process puts into the page it serves, and come while the page is at its address.

An AI can only ask: `--capture "what to capture"` (up to 4, each at most 20000 characters) on `new` and `ask`. With no `--image` the sketch then starts with no page. Above the canvas each request shows as "Your AI asks for a capture: ..." with a button that opens the capture dialog. The person picks, may draw, and presses Send as usual.

## The shortcut, and staying by the clock
`desktop.py`: one thread with an unseen window of its own holds the hotkey, the icon and the capture window. It runs only in a window process that serves the page itself. **Only the person reaches any of it:** the options and what was captured are bridge calls (`options_get`, `options_set`, `capture_pending`, `page_dirty`), with the page's token. No route or command presses the shortcut, opens the capture window, changes an option or tells that a capture was made.

**Options** (the status bar's button, or the icon's menu), kept in `options.json`:

| | At first | |
|---|---|---|
| Capture from any program with a shortcut | on, Ctrl+Shift+Print Screen | Ctrl, Shift, Alt and one of Print Screen, F1 to F11, A to Z, 0 to 9. A letter or digit needs two of Ctrl, Shift and Alt, an F key one; a stored shortcut that breaks this counts as the first one. A changed combination is registered only on **Use this shortcut** |
| Keep running by the clock when the window is closed | on | Off: closing ends the program, and the shortcut works only while it is open |
| Start with Windows | off | Installed only. Writes `"<exe>" --background` under `HKCU\Software\Microsoft\Windows\CurrentVersion\Run`, named `AI-Screenshot-Companion` (`... Test` for the test variant). Removed by unticking, by turning keeping off and by uninstalling |

The shortcut is registered with `RegisterHotKey` (no keyboard hook). If another program has it, the one before stays, or none, the person is told, and Options opens to pick another. `--background` starts with no window; it does nothing where the program already runs or keeping is off.

**Pressed**, the monitor with the mouse is copied and shown dimmed in a topmost window exactly over it (real pixels, whatever the scaling, also left of or above the main monitor). A click takes the window under the mouse, cut from that frozen picture; a drag of 5 pixels or more takes an area; Enter the whole monitor; Esc or a right click cancels. The shortcut does nothing while that window is up, while the program saves, ends or converts, or while another capture runs. This program's own windows that show on that monitor are hidden first and come back in every case; after a cancel without taking the keyboard from what had it.

- The capture window ends itself when it loses the keyboard, a monitor is added, removed or changed, anything in it fails, or after 2 minutes. Only Esc and the right click give the keyboard back to what had it; otherwise it is left where it went.
- The same rules as Capture hold: windows of this program are never picked; a protected window, or black, adds nothing and says so.
- The picture waits in memory. The window comes to the front and the page adds every waiting one, one after the other, as a new page of the sketch that is open by then ("Edge 1", "Screen 2" or "Area"), with the number tool; while a dialog is open or a send runs, after that. A save for closing or switching takes them first, and quitting waits for one being cut out.
- A picture that cannot be added (over 32 MB, protected, any failure) is said in a box in the window, which comes to the front.

**By the clock.** Only while Windows really shows the icon; if it did not add it, closing ends the program, and a window that was already hidden comes back after about 30 seconds of trying. Closing the window saves, then hides it; the page, the server, `wait` listeners and sends to Claude sessions go on. The first time, a notification says the program still runs and how to quit. The icon: a click opens the window; its menu has Open, Capture, Options and Quit. `open`, a second start and a double-clicked `.sketch` bring the window back. Quit saves, and shows the window with the reason if it cannot. The icon is put back when Explorer restarts. While Windows signs out, a program with nothing unsaved (an open text box counts as unsaved) lets it go ahead. Else it saves, for up to 4 seconds, and then lets it go ahead. It never ends itself for this: Windows does, and if another program stops the sign-out, this one goes on as before. A save that fails holds the sign-out up, and the window comes to the front with the reason.

## Sizes and scaling
The interface grows with the window: factor = (smaller of width/1600 and height/900) to the power 0.75, kept between 1 and 2.5, in CSS pixels, times the "Interface" setting in the status bar (80 to 200%; Ctrl+plus, Ctrl+minus, Ctrl+0 for 100%). Sizes in `style.css` are rem. The canvas is drawn at device pixels.

Screenshots are their own size. Pen, shape, text and pin sizes are chosen as for a 720p page and multiplied by page height / 720 (at least 1) when the object is made.

Moving or resizing an object the eraser has cut turns it into a picture of what is left.

## Pins
With the pin tool a click places a numbered pin; press and drag puts the number at the press and the arrow's tip where the button is let go (under 8 screen pixels counts as a click; Shift snaps to 45 degrees, Esc cancels). With Select, the number, line or head picks the pin and dragging moves all of it; its handles move the tip and the number on their own. A plain pin has one handle that pulls out an arrow, and a tip dropped back on the number makes it plain again.

**A box or a circle at the end** takes three clicks. The key held as the first goes down on the canvas decides: none an arrow (or a plain number), Shift a box, Ctrl a circle (Shift if both); later keys change nothing. The first click places the number, and dots follow the pointer. The second is the box's first corner or the circle's center; the shape is then sized live, a box to the pointer in any direction, a circle with its edge at the pointer. The third sets it: only then does the number's text get the focus, and the shape stays selected. A press that is dragged 8 screen pixels or more counts as two clicks, where it starts and where it is let go; the third is taken where it is let go. A third click within 8 pixels of the second gives the usual size (a box of 4 by 3 times the number's size from that corner, a circle 3 across). A banner says what the next click does. Until the third click the page holds a plain number and the shape is a preview, which is never saved, sent, copied or exported. Esc leaves the plain number and goes to its text; another tool or page, undo or any other change to the page leaves it too; zoom, scroll and pan end nothing. The three clicks are one undo step. With the pin tool, the handles of the selected number that has an arrow or a shape move and resize it at once, placing no number, and the focus goes back to its text if it was there. The line runs from the number's edge to the nearest point of the outline, with no head, and none where the number's center is inside the shape or they touch. The outline has the number's color and the thin contrasting edge, and no fill. It is one object; only the number, the dotted line and the outline can be clicked, not the empty middle. Selected, it has the number's handle, one at the shape's center to move the shape, and the shape's corners to resize it, by which a circle can be made an ellipse; of handles that overlap, the nearest counts. Rotate swaps the sides; flip, crop and resize keep the shape on the same part of the picture. The status line shows the keys while the pin tool is chosen.

A new number is 1 more than the highest on the page; numbers never shift. "Numbers on <page>" stands above the page's note while the page has a number: for each, the number in its color, its text and a delete button. Placing a number puts the cursor in its row; Enter or Esc goes back to the canvas with the same tool. (Where the panel was closed it opens for this and closes again.) Choosing a row selects the number on the picture and scrolls it into view; selecting a number marks its row. Deleting from either place removes both, and undo brings back both. Typing is one undo step for each visit to a field, and changes the page's fingerprint, so a sent page shows as edited since. A number on a hidden layer is dimmed, says so and is not sent. On a locked layer its text can be changed but it cannot be deleted. Tabs and other control characters typed or pasted into a text become spaces. A number with text is never turned into a picture: it stays a number when moved, rotated or flipped, also if the eraser has touched it, so a text is only lost if the person deletes the number. One of which less than a quarter is left by the eraser or the page's edge leaves the list.

## Narrow windows
Widths here are divided by the interface factor, so a larger interface switches layout sooner. Below 900px the side panel starts closed, opens over the canvas, and a Send button in the top bar opens it at Send. What is remembered about the panel is the wide layout's choice. Below 600px the top bar, color row and status bar wrap, the review strip stays one row until opened (without Rename and Delete while closed; opened, its buttons go on a row below), and the pointer and selection readouts are hidden.

## Commands
Installed: `"%LOCALAPPDATA%\Programs\AI-Screenshot-Companion\ai-screenshot-companion-cli.exe" ...` (messages give this full path, as it is not on PATH). From source: `python companion.py ...`, where `open` runs `app.py` with `build/venv`.

| Command | Does |
|---|---|
| `ask --title T --question Q [--choice C]... [--image PATH [--note TEXT]]... [--capture TEXT]...` | Makes a sketch with one page per picture (one blank 1280x720 page if none), and prints its ID and its page address |
| `new --title T [--image PATH [--note TEXT]]... [--capture TEXT]...` | The same, without a question |
| `wait --label L [--sketch ID] [--minutes N]` | Listens until a sketch is sent to it, prints its `brief.md` and exits 0. Exits 3 after N minutes, default 240. Exits 4, printing "AI-Screenshot-Companion was closed for an update", if `shutdown` removes its listener file. With `--sketch` it takes only that sketch |
| `open [ID or path]` | Starts the AI-Screenshot-Companion.exe beside it, or switches the open one to that sketch after saving. Returns when it is ready |
| `close` | Saves and closes the window, as its X does: the program may stay by the clock. Fails, leaving it open, if it cannot save |
| `status` | Whether the window is open or the program waits by the clock, and on which sketch |
| `list` | The sketches in `Sketches\` and those opened from elsewhere, newest first: ID, title, file, with unread sends marked |
| `read ID` | Prints the latest `brief.md` of that sketch and marks it read |
| `folder` | Shows the data folder, for the uninstaller |
| `shutdown [--check \| --done]` | For the installer and uninstaller. `--check` closes nothing and prints `In use` or `Not in use`. `--done` lets hooks wait again. Without either: Saves and ends every window's program, also one by the clock (failing, and leaving all as it is, if one cannot save), closes the program to hooks for 10 minutes (or until `--done`, Connect or the window's next start), then ends every `wait` and every Claude session's waiter. Returns once they and the program's other processes are gone, after about 10 s at most, else fails naming what still runs. Never kills anything. Sends in the line stay |
| `claude-hook` | What Claude Code's hooks run, once connected |
| `disconnect` | Takes the hooks out of Claude's settings, ends the waiters, clears the line and removes `start` |
| `remove-data --yes` | Moves what the program made in the data folder (the items listed under Files on disk) to the Recycle Bin, then removes the folder if it is empty. Other items stay and are named; so is a link standing where an item would be |

`--note` after an `--image` is the starting note of that picture. The page address answers only while the program or `server.py` runs; `open ID` is the usual way.

`open`, `close` and `status` use `PORT`, as the window does.

A send goes only to the listener it names, so two sessions never both act on it. Sends with no listener stay unread until `read`.

`remove-data` removes nothing if the window is open, if the data folder is a drive root, is or holds the home or Documents folder, or is a link or junction, if something holds an item open, or if the Recycle Bin would not take the items (not a local disk, turned off, too small, a path of 260 characters or more). Where Windows does not say how much the bin holds, more than 5% of the drive is refused. It never follows links and never deletes for good: the Windows shell is stopped before any item it does not mean to recycle. To see that an item is free it is renamed to `<name>.sketch-probe` and back; if it cannot be given its name back the error says where it is, and the next start puts a leftover one back.

## Request safety
Listens on 127.0.0.1 and [::1] only (the window's control port on 127.0.0.1 only). Refuses any request whose `Host` is not `127.0.0.1:<port>`, `localhost:<port>` or `[::1]:<port>`, and any POST or PUT whose `Origin` is something else or whose `Content-Type` is not the one the route expects. JSON bodies are limited to 32 MB. No route takes a path: files are opened only by the window's Open, by a start with a file, and by `open`, all on this computer.

Any program on this computer that can reach the port can use every route. It cannot take a picture, open a file or connect to Claude. It cannot list Claude sessions, send into one, start one or open a link into the Claude app. It can send to a `wait` session, as before.
