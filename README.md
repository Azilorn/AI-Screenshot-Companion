# AI-Screenshot-Companion

Draw on screenshots, pair each one with a note, and send them all to your AI agent in one go. Your agent can also open it to ask you something that is easier to point at than to describe.

It is a Windows desktop program that works with any AI agent that can run commands and read image files.

> **This project was made with AI.** The code, installer, tests and documentation were written by an AI agent (Claude) under a person's direction. See [Disclaimers](#disclaimers) before you install it.

![Numbered pins with dotted arrows pointing at parts of a battle screen](docs/images/pins.png)

## What it does

- **Numbered pins with arrows.** Click for a number, or drag to point a dotted arrow at the exact spot. Write "make 2 bigger" and your AI gets the pixel that pin 2 points to.
- **Several screenshots at once.** A strip along the top shows every screenshot with your drawing on it. Each has its own note. Send one, or all the ticked ones together.
- **Drawing tools.** Pen, highlighter, eraser, paint bucket, lines, arrows, boxes, ellipses and text, with a full color picker.
- **Layers.** Add, hide, lock, reorder and fade them. The screenshot sits on its own locked layer.
- **Crop, resize, rotate and flip**, with undo.
- **Your AI can ask you.** It opens the window with pictures, a question and choices, and carries on when you answer.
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
2. **Add picture:** paste, drag in or open a file.
3. Draw, drop pins and write a note for each screenshot.
4. Press **Send this one** or **Send ticked**.

Sending reaches your AI when it is waiting for you, which the skill sets up. If nothing is waiting, your work is saved and you get a line to paste into any AI chat that can read files on your PC. **Copy** works for chats that only take pasted pictures.

Godot users can also pick screens to render, if the project has a suitable `tools/screenshots.gd`. See [docs/design.md](docs/design.md).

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
- **AI makes mistakes.** Your agent can misread a drawing or a note. Check what it does.
- **Not affiliated** with Anthropic, OpenAI, Microsoft, Godot or any other company named here.

## Credits

- The example pictures show *Final Fantasy IX*. The game, its characters and its images belong to Square Enix and appear only to show the program marking up a screenshot. This project is not affiliated with, endorsed by or sponsored by Square Enix. The MIT licence does not cover those images.
- Software included in the installer is listed in [docs/third-party-licenses.md](docs/third-party-licenses.md).

## Build it from source

You need Windows, Python 3.13 and Inno Setup 6. The steps, file formats and commands are in [docs/design.md](docs/design.md).

## Licence

[MIT](LICENSE), except for the example game images named above.
