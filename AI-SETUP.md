# Setup guide for AI agents

You are an AI agent, and a person has asked you to set up AI-Screenshot-Companion: a Windows program for drawing on screenshots and sending them to you with notes. This guide works for any agent that can run commands and read files.

**Ask before each step marked "Ask".** Show the person what will happen and wait for a yes. If your own rules or your tools' permissions forbid a step, do not look for a way around it: give the person the command or the link instead.

## 1. Check the computer
- It must be Windows, 64-bit. Windows 11 is tested, Windows 10 is not. On anything else, stop and say so.
- If this file exists, it is already installed. Run it with `--version` and compare with the latest release:
  `%LOCALAPPDATA%\Programs\AI-Screenshot-Companion\ai-screenshot-companion-cli.exe`


## 2. Tell the person what they are installing
Say this in your own words before downloading:
- The code was written by AI and has had no independent human review or security audit.
- The installer is not signed, so Windows may warn about an unknown publisher.
- It installs for their user only, without administrator rights, and comes with no warranty.
- It can capture windows and screens, only when they press Capture or its shortcut (Ctrl+Shift+Print Screen).
- Closing its window leaves it running by the clock, so that the shortcut works; Options turns that off, and Quit on the icon ends it. It starts with Windows only if they tick that.
- Pictures and notes they send will be read by you, so your provider's terms and privacy policy apply.
- It can start a Claude session when they press Send. With **Show it in the Claude app** ticked that turns on Claude's Remote Control, and Anthropic then stores the session's transcript ([details](https://code.claude.com/docs/en/remote-control.md#connection-and-security)).
- If they connect it to Claude Code (step 7), their Claude settings file gets hooks, and each open session runs a small waiting process. One hook runs before each prompt: it only looks for the program's own reference, and stores nothing of prompts.

## 3. Download and check it (Ask)
In PowerShell:

```powershell
$dir = Join-Path $HOME 'Downloads\AI-Screenshot-Companion'
New-Item -ItemType Directory -Force $dir | Out-Null
$from = 'https://github.com/Azilorn/AI-Screenshot-Companion/releases/latest/download'
Invoke-WebRequest "$from/AI-Screenshot-Companion-Setup.exe" -OutFile "$dir\AI-Screenshot-Companion-Setup.exe" -UseBasicParsing
Invoke-WebRequest "$from/SHA256SUMS.txt" -OutFile "$dir\SHA256SUMS.txt" -UseBasicParsing
(Get-FileHash "$dir\AI-Screenshot-Companion-Setup.exe").Hash
Get-Content "$dir\SHA256SUMS.txt"
```

If the two hashes differ, delete the download, do not run it, and tell the person. A match shows that the download is complete and is the file in the release. It does not prove who made it.

## 4. Install it (Ask)
**Best: the person runs it.** Ask them to double-click `AI-Screenshot-Companion-Setup.exe`. They see each page and any Windows warning.

**If they want you to do it:**

```powershell
$dir = Join-Path $HOME 'Downloads\AI-Screenshot-Companion'
$setup = Start-Process "$dir\AI-Screenshot-Companion-Setup.exe" -ArgumentList '/VERYSILENT','/SUPPRESSMSGBOXES','/NORESTART' -Wait -PassThru
$setup.ExitCode
```

`0` means it installed. Anything else means that it did not finish: say so, and let the person run it themselves. A silent install skips the questions, so tell the person first that it adds a desktop shortcut, and that an open older version is saved and closed. Updating from version 1 also turns each sketch into a `.sketch` file the first time the program starts. The originals are kept. Never turn off Windows security features to make it run.

**Some agent apps run programs in a private area** that the rest of Windows does not see. If you installed it yourself, ask the person to look for AI-Screenshot-Companion in their Start menu. If it is not there, they need to run the installer themselves.

## 5. Check that it works
```powershell
& "$env:LOCALAPPDATA\Programs\AI-Screenshot-Companion\ai-screenshot-companion-cli.exe" --version
& "$env:LOCALAPPDATA\Programs\AI-Screenshot-Companion\ai-screenshot-companion-cli.exe" open
```
A window should open. Leave it open for the person.

## 6. Add the skill (Ask)
The skill tells you how to open the program, wait for a sketch and read it:
<https://raw.githubusercontent.com/Azilorn/AI-Screenshot-Companion/main/skills/ai-screenshot-companion/SKILL.md>

Show the person where it will go, then save it:
- **Claude Code:** `~/.claude/skills/ai-screenshot-companion/SKILL.md`
- **Another agent with skills in this format:** its own personal skills folder. Check its documentation for the place.
- **An agent without skills:** add the text below the `---` header to its personal or global instructions, or use step 8.
- **A chat without commands or file access:** it cannot use the skill. The person can still use **Copy** and paste the picture into the chat.

Do not replace a different skill with the same name without asking. The person may need to start a new session before it is found.

## 7. Claude Code: connect (optional, the person does it)
In the program's window, under "Send to", they can press **Connect to Claude**. It shows the addition to `~/.claude/settings.json` (or `settings.json` in `CLAUDE_CONFIG_DIR`) and changes it only when they press **Connect**. It needs Claude Code 2.1.139 or later. Open sessions then appear in "Send to" and receive sends without running `wait`. Each runs one small waiting process.

"Send to" also has **New Claude session**. Where Claude Code for the terminal is installed and signed in, **Start automatically** starts it in a minimized terminal window of its own, which must stay open; **Show it in the Claude app** turns on Remote Control for it. Otherwise, where the Claude desktop app is installed, the app opens with the folder and a message filled in and the person presses Enter once there. Starting needs no connection (without one, every send starts another session); Started, and "Send to" following the new session, do. If they connected with version 2.1, the button reads **Update Claude connection**.

To get Claude Code for the terminal (Ask; the person signs in themselves): in PowerShell `irm https://claude.ai/install.ps1 | iex`, then `claude auth login`. The program finds `claude.exe` in `~\.local\bin`, also when that is not on PATH.

Tell them about the button; do not add the hooks yourself. Other AI tools cannot be connected this way: they use `wait` or the line to paste.

## 8. Add it to one project (optional, Ask)
Ask whether they want this in the project they are working on. If they do, find its instruction file: `CLAUDE.md`, `AGENTS.md`, `GEMINI.md`, `.github/copilot-instructions.md`, `.cursor/rules/` or whatever that agent reads. Show the exact text and the file, then add it without changing anything else:

```markdown
## AI-Screenshot-Companion
- An installed Windows program for drawing on screenshots and sending them to the AI, used through the `ai-screenshot-companion` skill.
- Open it when a question about layout, placement or looks is easier to answer by drawing. Keep other questions in chat.
- When a sketch arrives, read every picture together with its own note, and report back by screenshot name and pin number.
```

If the agent has no skills, replace "used through the skill" with the path of the command program from step 1, and add the commands it needs from the skill.

If the instruction file is shared through git, say that the note will reach everyone who uses the project, including people who have not installed the program.

## 9. Report back
Say what was installed and where, which files you added or changed, and how to undo it.

## Removing it
Ask first, and do only the parts they want:
1. **Program:** the person opens Settings > Apps > Installed apps, and uninstalls AI-Screenshot-Companion. Their sketches are kept unless they tick the box, which sends them to the Recycle Bin. Uninstalling also takes its hooks out of the Claude settings; to do only that, they press **Disconnect from Claude**.
2. **Skill:** delete the `ai-screenshot-companion` folder you added in step 6.
3. **Project note:** remove the section you added in step 8 and nothing else.
4. **Download:** delete the two files from step 3, and their folder only if it is then empty.

Never delete `Documents\AI-Screenshot-Companion Files` yourself: it holds the person's sketches.
