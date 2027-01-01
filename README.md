# AI-Screenshot-Companion

Draw on screenshots, pair each one with a note, and send them all to your AI agent in one go. Your agent can also open it to ask you something that is easier to point at than to describe.

It is a Windows desktop program. It captures **any program on your screen**, and works with any AI agent that can run commands and read image files.

> **This project was made with AI.** The code, installer, tests and documentation were written by an AI agent (Claude) under a person's direction. See [Disclaimers](#disclaimers) before you install it.

![Numbered pins with dotted arrows pointing at parts of a battle screen](docs/images/pins.png)

## What it does

- **Capture any program.** Press **Ctrl+Shift+Print Screen** wherever you are, then drag an area, click a window, or press Enter for the whole screen: it is ready to mark up. Or use the **Capture** button, with a short delay to open a menu first.
- **Hide what must not be sent.** The Hide tool paints over pixels for good, in every picture of that screenshot.
- **Close-ups.** With a large screenshot, a piece at full size goes along for each number, so your AI can read small text.
- **Numbered pins with arrows.** Click for a number, or drag to point a dotted arrow at the exact spot, and type what you mean by it. Hold **Shift** to end in a box, or **Ctrl** to end in a circle, around the part you mean, in three clicks: the number, then the box's first corner or the circle's center, then its size. Then type the text, and move or resize it by its handles. Your AI gets each number's text and the pixel it points to, or the area it surrounds.
- **Send to an open Claude Code session**, as often as you like, and see that it was delivered.
- **Start a new Claude session from Send**, in the project you pick and with the name you type. With Claude Code for the terminal it starts by itself.
- **Several screenshots at once.** A strip along the top shows every screenshot with your drawing on it. Each has its own note. Send one, or all the ticked ones together.
- **Drawing tools.** Pen, highlighter, eraser, paint bucket, lines, arrows, boxes, ellipses and text, with a full color picker.
- **Layers.** Add, hide, lock, reorder and fade them. The screenshot sits on its own locked layer.
- **Crop, resize, rotate and flip**, with undo.
- **Your AI can ask you.** It opens the window with pictures, a question and choices, and carries on when you answer. It can ask for a capture too, but only you can take one, and it sees nothing until you press Send.
- **Sketches are ordinary files.** Each one is a single `.sketch` file that you can rename, copy and double-click in Explorer. It saves as you draw.
- **Copy or export** a flat picture at any time.
- **Scales up to 4K**, with an adjustable interface size.

| Layers, colors and text | Several screenshots, each with its own note |
|---|---|
| ![Layers, colors and a text note on an equipment menu](docs/images/layers.png) | ![The review strip with three marked-up screenshots](docs/images/review-strip.png) |

## Install

**You need:** Windows 11 (64-bit). It needs Microsoft's WebView2 Runtime, which Windows 11 already has. Windows 10 may work but has not been tested. There is no Linux or macOS version.

### Yourself
1. Download `AI-Screenshot-Companion-Setup.exe` from the [latest release](https://github.com/Azilorn/AI-Screenshot-Companion/releases/latest).
2. Run it. Windows may warn about an unknown publisher, because the installer is not signed. If you are happy to go on, choose **More info**, then **Run anyway**. To check the file first, compare its SHA256 with `SHA256SUMS.txt` in the release:
   ```powershell
   Get-FileHash .\AI-Screenshot-Companion-Setup.exe
   ```
3. It installs for your user only and needs no administrator rights.

To let your AI use it, also follow the next section, or add the [skill](skills/ai-screenshot-companion/SKILL.md) yourself.

### With your AI agent
Paste this to your agent:

```text
Read https://raw.githubusercontent.com/Azilorn/AI-Screenshot-Companion/main/AI-SETUP.md and set up AI-Screenshot-Companion for me. Ask me before you install anything or change my instruction files.
```

[AI-SETUP.md](AI-SETUP.md) covers downloading, checking, installing, adding the skill, and adding a short note to one project's instruction file (`CLAUDE.md`, `AGENTS.md` or similar) if you want it.

## Use it

1. Ask your AI to open AI-Screenshot-Companion, or open it from the Start menu.
2. Press **Add scene** and choose **Open file**, **Capture** or **Blank page**. You can also paste a picture or drag one in.
3. Draw, drop pins and write a note for each screenshot.
4. Press **Send this one** or **Send ticked**.

### By the clock
Closing the window saves, then leaves the program running by the clock, so that the shortcut works at any time. Click its icon to open it. **To quit, right-click the icon and choose Quit.** Waiting like this it uses about 130 MB of memory, as much as with the window open, most of it the WebView2 browser that shows the page. **Options** (bottom of the window) changes the shortcut, turns staying by the clock off (closing then quits), and has **Start with Windows**, off until you tick it.

### Hide
Choose **Hide** (R) and drag over a password, a name or anything else. **A box or a fill drawn over something does not hide it**: the original screenshot is sent too. Only Hide removes the pixels.

- Undo works until the sketch is closed (closing the window counts). Then it is final.
- Your own drawing, text and numbers stay, so do not write a secret there yourself.
- It works on one screenshot at a time. If another screenshot uses the same picture, you are told, and you hide it there too.
- If the screenshot was sent before **from this sketch**, you are offered to remove its pictures from the program's Sent folder. Sends of the same picture from other sketches stay. What your AI has already seen cannot be taken back.
- It cannot reach copies made elsewhere: files you copied or exported, your clipboard, earlier versions kept by OneDrive or a backup, and for a sketch from version 1 the originals in `Old format`.

**Open** finds your earlier sketches. They are in `Documents\AI-Screenshot-Companion Files\Sketches`.

Sending reaches your AI when it is waiting for you, which the skill sets up. If nothing is waiting, your work is saved and you get a line to paste into any AI chat that can read files on your PC. **Copy** works for chats that only take pasted pictures.

### A new Claude session
Choose **New Claude session** under "Send to", pick a project folder, type a name if you like, and press Send.

- **Start automatically** (ticked where Claude Code for the terminal is found): the session starts by itself in a terminal window of its own, minimized. Nothing to press. **The window must stay open**: closing it ends the session. Until you have connected (below), every send starts another session.
- **Show it in the Claude app** (ticked at first): turns on Claude's [Remote Control](https://code.claude.com/docs/en/remote-control.md) for that session, so that you can see and steer it in the Claude app and from your other devices; Anthropic stores its conversation. Remote Control needs a claude.ai subscription.
- If Claude has a question first, such as whether to trust a folder that is new to it, or to sign in, the page says after 15 seconds that it is taking longer than usual and has **Show window**, which also stays while the session runs, for its permission questions. The program never answers for you.
- **Unticked**, or without Claude Code for the terminal: the Claude desktop app opens with the folder and a message filled in, and you **press Enter** there.

The page shows Started, and "Send to" changes to the new session while it is open, once you have connected (below). Starting works without that.

**To get Claude Code for the terminal**, run in PowerShell `irm https://claude.ai/install.ps1 | iex`, then `claude auth login`. The program finds it in `~\.local\bin`, also when that is not on your PATH.

### With Claude Code
Press **Connect to Claude** under "Send to". It shows what it adds to your Claude settings (`~/.claude/settings.json`, or `settings.json` in `CLAUDE_CONFIG_DIR`) and changes the file only after you press **Connect**. It adds hooks, one of which runs before each prompt: it only looks for the program's own reference, and stores nothing of your prompts. The whole file is written again with its other contents kept, and the first time a copy stays beside it (`settings.json.before-ai-screenshot-companion`). The copy holds whatever your file held, keys and tokens included, so treat it the same way, or delete it. It needs Claude Code 2.1.139 or later.

- Your open sessions then appear in "Send to". One that has not joined yet joins after its next reply.
- **Each open session runs one small waiting process** from this program, until the session ends. `claude -p` and SDK runs get none.
- A send shows as Waiting for its turn, Sent, then Delivered. Delivered means that the session's transcript file, which is searched for the send's reference and nothing else, shows that Claude has it.
- **Waiting in Claude** means that Claude is keeping it: type anything in that session and it will read it.
- Every send still waiting has a **Cancel**. After a day it is no longer sent by itself: press **Send again** or **Cancel**.
- Sessions are listed and sent to only in the program's window, not when the page is open in a web browser.
- Connected by version 2.1? Press **Update Claude connection** for names. Sending goes on working until you do.
- **Disconnect from Claude**, in the same place, takes the hooks out again and clears what is waiting. So does uninstalling. If the installed program is broken and cannot do it, open your Claude settings and, under `hooks`, delete the entries of `SessionStart`, `Stop`, `SessionEnd` and `UserPromptSubmit` whose `command` ends in `ai-screenshot-companion-cli.exe`.

Some programs block screen capture, such as video players with protected films. AI-Screenshot-Companion then says so and adds nothing. A game or chat overlay that covers the whole screen can also stop a window from being captured: use Screen or Area, or close the overlay.

## Update

Run the newer installer. It saves and closes the program first, and keeps your sketches. Connected Claude sessions join again at their next reply. **Before going back to 2.3 or older, untick Start with Windows** in Options: they do not know how to start without a window. Also disconnect first: older versions do not take all the hooks out, and with 2.0 each prompt in Claude gets a line `2.0.0` added to it.

**From version 1:** each sketch becomes a `.sketch` file the first time 2.0 starts. The originals are kept in `Documents\AI-Screenshot-Companion Files\Old format`. Delete that folder yourself once you are happy. The project screens feature of version 1 is gone: use **Capture**, or let your AI add picture files.

## Uninstall

Open Windows **Settings > Apps > Installed apps**, find **AI-Screenshot-Companion** and choose **Uninstall**.

- **Your sketches are kept** unless you tick the box to delete them. They are in `Documents\AI-Screenshot-Companion Files`.
- **If you tick it,** the sketches in that folder go to the Recycle Bin. Sketches you saved anywhere else are never touched. If Windows cannot put them there, nothing in that folder is deleted for good.
- **What the uninstaller does not remove:** the skill and any note your AI added to your instruction files. [AI-SETUP.md](AI-SETUP.md#removing-it) says how to remove them.

## Disclaimers

- **AI-generated.** An AI agent wrote the code, installer, tests and documentation. It has automated tests and AI reviews, but no independent human code review or security audit. Read the source if that matters to you.
- **No warranty.** It is provided as is, under the [MIT licence](LICENSE). You use it at your own risk. Keep backups of anything you cannot lose.
- **Unsigned installer.** Windows cannot confirm who published it. Download it only from this repo's releases.
- **Show it in the Claude app** turns on Claude's Remote Control. While it is connected, Anthropic stores the session's transcript (your messages, Claude's replies and what its tools did) so that other devices stay in step, and you can steer the session from them. Untick it if you do not want that; [what it sends](https://code.claude.com/docs/en/remote-control.md#connection-and-security) is Anthropic's to say.
- **What you send goes to your AI.** The program has no account, tracking or upload of its own, and its local server only accepts connections from your PC, so other programs on your PC can use it too. When you press Send, your AI agent reads the pictures and notes, and its provider's terms and privacy policy apply. Do not send passwords, personal details or confidential work unless you are allowed to.
- **Captures can show more than you meant,** such as a notification or a name in a window title. Look at each picture before you send it, and use Hide where needed.
- **Sketch files from other people** can hold text that your AI will read. Open only files you trust, and check the notes before you send them on.
- **AI makes mistakes.** Your agent can misread a drawing or a note. Check what it does.
- **Not affiliated** with Anthropic, OpenAI, Microsoft or any other company named here.

## Credits

- The example pictures show *Final Fantasy IX*. The game, its characters and its images belong to Square Enix and appear only to show the program marking up a screenshot. This project is not affiliated with, endorsed by or sponsored by Square Enix. The MIT licence does not cover those images.
- Software included in the installer is listed in [docs/third-party-licenses.md](docs/third-party-licenses.md).

## Build it from source

You need Windows, Python 3.13 and Inno Setup 6. The steps, file formats and commands are in [docs/design.md](docs/design.md). After the first build, run the tests with `build\venv\Scripts\python.exe test_companion.py`: two of them need packages that the build installs there.

## Licence

[MIT](LICENSE), except for the example game images named above.
