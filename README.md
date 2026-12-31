# AI-Screenshot-Companion

Draw on screenshots, pair each one with a note, and send them all to your AI agent in one go. Your agent can also open it to ask you something that is easier to point at than to describe.

It is a Windows desktop program. It captures **any program on your screen**, and works with any AI agent that can run commands and read image files.

> **This project was made with AI.** The code, installer, tests and documentation were written by an AI agent (Claude) under a person's direction. See [Disclaimers](#disclaimers) before you install it.

![Numbered pins with dotted arrows pointing at parts of a battle screen](docs/images/pins.png)

## What it does

- **Capture any program.** Pick an open window, take a whole screen, or freeze the screen and drag around an area. A short delay gives you time to open a menu.
- **Numbered pins with arrows.** Click for a number, or drag to point a dotted arrow at the exact spot. Write "make 2 bigger" and your AI gets the pixel that pin 2 points to.
- **Several screenshots at once.** A strip along the top shows every screenshot with your drawing on it. Each has its own note. Send one, or all the ticked ones together.
- **Drawing tools.** Pen, highlighter, eraser, paint bucket, lines, arrows, boxes, ellipses and text, with a full color picker.
- **Layers.** Add, hide, lock, reorder and fade them. The screenshot sits on its own locked layer.
- **Crop, resize, rotate and flip**, with undo.
- **Your AI can ask you.** It opens the window with pictures, a question and choices, and carries on when you answer. It can ask for a capture too, but only you can take one, and it sees nothing until you press Send.
- **Screens from any project.** Optional: a project can list its screens and the command that makes a picture of each.
- **Saves as you draw.** Copy to the clipboard or export a PNG at any time.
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
2. Press **Capture**, or **Add picture** to paste, drag in or open a file.
3. Draw, drop pins and write a note for each screenshot.
4. Press **Send this one** or **Send ticked**.

Sending reaches your AI when it is waiting for you, which the skill sets up. If nothing is waiting, your work is saved and you get a line to paste into any AI chat that can read files on your PC. **Copy** works for chats that only take pasted pictures.

Some programs block screen capture, such as video players with protected films. AI-Screenshot-Companion then says so and adds nothing. A game or chat overlay that covers the whole screen can also stop a window from being captured: use Screen or Area, or close the overlay.

### Screens from your own project (optional)
If your project can make its own screenshots, add a `companion-screens.json` to its folder:

```json
{
  "screens": ["home", "settings-page"],
  "command": ["node", "tools/shot.js", "{name}", "{out}", "{width}", "{height}"]
}
```

Choose the folder in **Settings**, and its screens appear under **Add picture**. The command runs once for each screen and must write a PNG to `{out}`. Before it runs for the first time, you are shown the command and asked to approve it, and again if it changes. There are examples for [a website](docs/examples/website) and [any script](docs/examples/script).

Godot projects can use this too, or a `tools/screenshots.gd` as described in [docs/design.md](docs/design.md).

## Update

Run the newer installer. It saves and closes the program first, and keeps your sketches and settings.

## Uninstall

Open Windows **Settings > Apps > Installed apps**, find **AI-Screenshot-Companion** and choose **Uninstall**.

- **Your sketches are kept** unless you tick the box to delete them. They are in `Documents\AI-Screenshot-Companion Files`.
- **If you tick it,** your sketches and settings go to the Recycle Bin. If Windows cannot put them there, nothing in that folder is deleted for good.
- **What the uninstaller does not remove:** the skill and any note your AI added to your instruction files. [AI-SETUP.md](AI-SETUP.md#removing-it) says how to remove them.

## Disclaimers

- **AI-generated.** An AI agent wrote the code, installer, tests and documentation. It has automated tests and AI reviews, but no independent human code review or security audit. Read the source if that matters to you.
- **No warranty.** It is provided as is, under the [MIT licence](LICENSE). You use it at your own risk. Keep backups of anything you cannot lose.
- **Unsigned installer.** Windows cannot confirm who published it. Download it only from this repo's releases.
- **What you send goes to your AI.** The program has no account, tracking or upload of its own, and its local server only accepts connections from your PC. When you press Send, your AI agent reads the pictures and notes, and its provider's terms and privacy policy apply. Do not send passwords, personal details or confidential work unless you are allowed to.
- **Captures can show more than you meant,** such as a notification or a name in a window title. Look at each picture before you send it.
- **Project commands run on your PC as you.** Approve one only if you trust the project. Approval covers the command you were shown, not later changes to the scripts it runs. A Godot project you choose in Settings runs its script without asking.
- **AI makes mistakes.** Your agent can misread a drawing or a note. Check what it does.
- **Not affiliated** with Anthropic, OpenAI, Microsoft, Godot or any other company named here.

## Credits

- The example pictures show *Final Fantasy IX*. The game, its characters and its images belong to Square Enix and appear only to show the program marking up a screenshot. This project is not affiliated with, endorsed by or sponsored by Square Enix. The MIT licence does not cover those images.
- Software included in the installer is listed in [docs/third-party-licenses.md](docs/third-party-licenses.md).

## Build it from source

You need Windows, Python 3.13 and Inno Setup 6. The steps, file formats and commands are in [docs/design.md](docs/design.md). After the first build, run the tests with `build\venv\Scripts\python.exe test_companion.py`: two of them need packages that the build installs there.

## Licence

[MIT](LICENSE), except for the example game images named above.
