# Setup guide for AI agents

You are an AI agent, and a person has asked you to set up AI-Screenshot-Companion: a Windows program for drawing on screenshots and sending them to you with notes. This guide works for any agent that can run commands and read files.

**Ask before each step marked "Ask".** Show the person what will happen and wait for a yes. If your own rules or your tools' permissions forbid a step, do not look for a way around it: give the person the command or the link instead.

## 1. Check the computer
- It must be Windows, 64-bit. Windows 11 is tested, Windows 10 is not. On anything else, stop and say so.
- If this file exists, it is already installed. Run it with `--version` and compare with the latest release:
  `%LOCALAPPDATA%\Programs\AI-Screenshot-Companion\ai-screenshot-companion-cli.exe`

- If the folder `%LOCALAPPDATA%\Programs\Sketch` exists, they have the older version, called Sketch. Setup replaces it and moves its sketches, and asks about that on screen. In that case do not install silently: the person runs the installer in step 4.

## 2. Tell the person what they are installing
Say this in your own words before downloading:
- The code was written by AI and has had no independent human review or security audit.
- The installer is not signed, so Windows may warn about an unknown publisher.
- It installs for their user only, without administrator rights, and comes with no warranty.
- It can capture windows and screens, only when they press Capture.
- Pictures and notes they send will be read by you, so your provider's terms and privacy policy apply.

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

`0` means it installed. Anything else means that it did not finish: say so, and let the person run it themselves. A silent install skips the questions, so tell the person first that it adds a desktop shortcut, and that an open older version is saved and closed. Never turn off Windows security features to make it run.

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
- **An agent without skills:** add the text below the `---` header to its personal or global instructions, or use step 7.
- **A chat without commands or file access:** it cannot use the skill. The person can still use **Copy** and paste the picture into the chat.

Do not replace a different skill with the same name without asking. The person may need to start a new session before it is found.

## 7. Add it to one project (optional, Ask)
Ask whether they want this in the project they are working on. If they do, find its instruction file: `CLAUDE.md`, `AGENTS.md`, `GEMINI.md`, `.github/copilot-instructions.md`, `.cursor/rules/` or whatever that agent reads. Show the exact text and the file, then add it without changing anything else:

```markdown
## AI-Screenshot-Companion
- An installed Windows program for drawing on screenshots and sending them to the AI, used through the `ai-screenshot-companion` skill.
- Open it when a question about layout, placement or looks is easier to answer by drawing. Keep other questions in chat.
- When a sketch arrives, read every picture together with its own note, and report back by screenshot name and pin number.
```

If the agent has no skills, replace "used through the skill" with the path of the command program from step 1, and add the commands it needs from the skill.

If the instruction file is shared through git, say that the note will reach everyone who uses the project, including people who have not installed the program.

## 8. Let the project make its own pictures (optional, Ask)
Offer this only if the project already has a way to take screenshots by command, or the person asks for one. Otherwise the **Capture** button is enough.

Add a `companion-screens.json` to the project folder. The format and two examples are in [docs/examples](https://github.com/Azilorn/AI-Screenshot-Companion/tree/main/docs/examples). Show the person the file first. They choose the folder in Settings and approve the command in the window. Only they can approve it: do not edit the program's settings file.

## 9. Report back
Say what was installed and where, which files you added or changed, and how to undo it.

## Removing it
Ask first, and do only the parts they want:
1. **Program:** the person opens Settings > Apps > Installed apps, and uninstalls AI-Screenshot-Companion. Their sketches are kept unless they tick the box, which sends them to the Recycle Bin.
2. **Skill:** delete the `ai-screenshot-companion` folder you added in step 6.
3. **Project note:** remove the section you added in step 7, and the `companion-screens.json` from step 8 if you made it, and nothing else.
4. **Download:** delete the two files from step 3, and their folder only if it is then empty.

Never delete `Documents\AI-Screenshot-Companion Files` yourself: it holds the person's sketches.
