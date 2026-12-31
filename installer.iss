; AI-Screenshot-Companion's installer and uninstaller, for Inno Setup 6. build.py compiles it, passing
; /DAppVersion=x.y.z from VERSION and, for the test variant, /DTest.
#ifndef AppVersion
  #error Compile with build.py, which passes the version
#endif
; OldName and OldAppId are the program as it was called before 1.2.0, which Setup moves from.
#ifdef Test
  #define AppName "AI-Screenshot-Companion Test"
  #define AppId "F711E4B9-D8A5-4936-A657-ACBA141F9098"
  #define ProgramFolder "AI-Screenshot-Companion-Test"
  #define OutputName "AI-Screenshot-Companion-Setup-Test"
  #define OldName "Sketch Test"
  #define OldAppId "8F4C2A1E-6B7D-4E59-9C3A-7D1B5E2F0A94"
#else
  #define AppName "AI-Screenshot-Companion"
  #define AppId "FCC0CA34-2E17-481E-AAEF-B31C60DD5014"
  #define ProgramFolder "AI-Screenshot-Companion"
  #define OutputName "AI-Screenshot-Companion-Setup"
  #define OldName "Sketch"
  #define OldAppId "3D9A7C52-1E84-4B6F-A2D0-5C8E9F147B3A"
#endif
#define AppExe "AI-Screenshot-Companion.exe"
#define CliExe "ai-screenshot-companion-cli.exe"
#define Link "https://github.com/Azilorn/AI-Screenshot-Companion"
#define UninstallKeys "Software\Microsoft\Windows\CurrentVersion\Uninstall\"
#define UninstallKey UninstallKeys + "{" + AppId + "}_is1"
#define OldUninstallKey UninstallKeys + "{" + OldAppId + "}_is1"
#define WebView2 "Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"

[Setup]
AppId={{{#AppId}}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher=Azilorn
AppPublisherURL={#Link}
AppSupportURL={#Link}
AppUpdatesURL={#Link}
VersionInfoVersion={#AppVersion}
; Per user, no elevation. An AI's skill looks for %LOCALAPPDATA%\Programs\AI-Screenshot-Companion.
PrivilegesRequired=lowest
DefaultDirName={autopf}\{#AppName}
DisableDirPage=yes
DisableProgramGroupPage=yes
MinVersion=10.0
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=dist
OutputBaseFilename={#OutputName}
SetupIconFile=companion.ico
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
; The program is closed by its own shutdown command, which saves first. Nothing is ever killed.
CloseApplications=no

[Tasks]
Name: desktopicon; Description: "Create a desktop shortcut"

[InstallDelete]
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "dist\{#ProgramFolder}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "docs\third-party-licenses.md"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
; The move comes after the new files are in place and before the shortcuts are made.
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExe}"; BeforeInstall: MoveFromOld
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExe}"; Description: "Open {#AppName}"; Flags: postinstall nowait skipifsilent

[UninstallDelete]
Type: filesandordirs; Name: "{app}\_internal"
Type: dirifempty; Name: "{app}"

[Code]
// Setup's exit code when the files were installed but the old data was not moved.
#define MoveFailedCode 10

var
  DeleteData, MoveFailed: Boolean;

// Runs a command program. Output is what it printed, or why it could not be run. Code is the
// program's exit code, or -1 if it could not be run.
function RunAt(Exe, Parameters: String; var Code: Integer; var Output: String): Boolean;
var
  I: Integer;
  Printed: TExecOutput;
begin
  Output := '';
  Code := -1;
  try
    Result := ExecAndCaptureOutput(Exe, Parameters, '',
      SW_HIDE, ewWaitUntilTerminated, Code, Printed);
    // Code is then Windows' own error, which must not pass for an exit code.
    if not Result then
    begin
      Output := Exe + ' could not be started: ' + SysErrorMessage(Code) + #13#10;
      Code := -1;
    end;
    Result := Result and (Code = 0);
    for I := 0 to GetArrayLength(Printed.StdOut) - 1 do
      Output := Output + Printed.StdOut[I] + #13#10;
    for I := 0 to GetArrayLength(Printed.StdErr) - 1 do
      Output := Output + Printed.StdErr[I] + #13#10;
  except
    Result := False;
    Output := GetExceptionMessage;
  end;
  Log(Exe + ' ' + Parameters + ': ' + Output);
end;

// The command program being installed, or installed.
function CliPath: String;
begin
  Result := ExpandConstant('{app}\{#CliExe}');
end;

function RunCli(Parameters: String; var Output: String): Boolean;
var
  Code: Integer;
begin
  Result := RunAt(CliPath, Parameters, Code, Output);
end;

// Where the program is installed under its old name, or ''.
function OldFolder: String;
begin
  if not RegQueryStringValue(HKCU, '{#OldUninstallKey}', 'InstallLocation', Result) then
    Result := ''
  else
    Result := AddBackslash(Result);
end;

// False if the command program is missing or cannot start, as after an update that was cut off.
// Such a program cannot be asked anything, and must not stop Setup or uninstalling.
function ProgramRuns(Exe: String): Boolean;
var
  Code: Integer;
  Output: String;
begin
  Result := FileExists(Exe) and RunAt(Exe, '--version', Code, Output);
end;

// Closes the program and ends its waiting sessions. Answers why it could not, or ''.
// With a broken program it does nothing: Inno then deals with any file in use.
function ShutDown(Exe, Name: String): String;
var
  Code: Integer;
  Output: String;
begin
  Result := '';
  if ProgramRuns(Exe) and not RunAt(Exe, 'shutdown', Code, Output) then
    Result := Name + ' could not be closed, so nothing was changed.' + #13#10#13#10 + Output;
end;

function HasWebView2(Root: Integer; Key: String): Boolean;
var
  Version: String;
begin
  Result := RegQueryStringValue(Root, Key, 'pv', Version) and (Version <> '') and (Version <> '0.0.0.0');
end;

function InitializeSetup: Boolean;
var
  Installed: String;
  Old, New: Int64;
begin
  Result := True;
  if RegQueryStringValue(HKCU, '{#UninstallKey}', 'DisplayVersion', Installed)
    and StrToVersion(Installed, Old) and StrToVersion('{#AppVersion}', New)
    and (ComparePackedVersion(Old, New) > 0) then
    Result := SuppressibleMsgBox('{#AppName} ' + Installed + ' is installed, which is newer than '
      + 'this {#AppVersion}. Install the older version over it?',
      mbConfirmation, MB_YESNO or MB_DEFBUTTON2, IDNO) = IDYES;
  if Result and not HasWebView2(HKLM32, 'SOFTWARE\{#WebView2}')
    and not HasWebView2(HKCU, 'Software\{#WebView2}') then
    SuppressibleMsgBox('{#AppName} shows its window with the Microsoft Edge WebView2 Runtime, which '
      + 'is not on this computer.' + #13#10#13#10 + 'Get it from '
      + 'https://developer.microsoft.com/microsoft-edge/webview2/' + #13#10#13#10
      + 'Setup goes on, and the window will work once it is installed.', mbInformation, MB_OK, IDOK);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Output: String;
begin
  Result := '';
  if OldFolder <> '' then
  begin
    if SuppressibleMsgBox('{#OldName} is now called {#AppName}.' + #13#10#13#10
      + 'Setup will save and close {#OldName}, and sessions waiting for a sketch will stop '
      + 'waiting. It will then install {#AppName}, move your sketches and settings to its folder '
      + 'and remove {#OldName}.', mbConfirmation, MB_OKCANCEL, IDOK) <> IDOK then
      Result := 'Setup was cancelled, so nothing was closed or changed.';
  end
  else if not WizardSilent and ProgramRuns(CliPath)
    and not (RunCli('shutdown --check', Output) and (Pos('Not in use', Output) = 1)) then
    if SuppressibleMsgBox('{#AppName} will be saved and closed to update it, and sessions waiting '
      + 'for a sketch will stop waiting.', mbConfirmation, MB_OKCANCEL, IDOK) <> IDOK then
      Result := 'The update was cancelled, so nothing was closed or changed.';
  if (Result = '') and (OldFolder <> '') then
    Result := ShutDown(OldFolder + 'sketch-cli.exe', '{#OldName}');
  if Result = '' then
    Result := ShutDown(CliPath, '{#AppName}');
end;

// Removes the program as it was called. Its silent uninstall never deletes data.
procedure RemoveOld;
var
  Command: String;
  Code: Integer;
begin
  if not RegQueryStringValue(HKCU, '{#OldUninstallKey}', 'QuietUninstallString', Command) then
    Exit;
  // "<path>" /SILENT
  Delete(Command, 1, 1);
  Command := Copy(Command, 1, Pos('"', Command) - 1);
  if not Exec(Command, '/VERYSILENT /SUPPRESSMSGBOXES /NORESTART', '', SW_HIDE,
    ewWaitUntilTerminated, Code) or (Code <> 0) then
    SuppressibleMsgBox('{#OldName} could not be removed. You can remove it in Settings > Apps.',
      mbInformation, MB_OK, IDOK);
  Log('Removed {#OldName} with ' + Command + ', code ' + IntToStr(Code));
end;

// The program does the move, so that the rule is in one place. It also does it when it starts.
procedure MoveFromOld;
var
  Code: Integer;
  Output: String;
begin
  if not RunAt(CliPath, 'move-data', Code, Output) then
  begin
    // 23: both data folders exist, which leaves the old one and still removes the old program.
    if Code <> 23 then
    begin
      MoveFailed := True;
      Log('The data of {#OldName} was not moved. Setup will exit with code {#MoveFailedCode}.');
      if OldFolder <> '' then
        Output := Output + #13#10 + '{#OldName} was not removed. Run this Setup again once that is '
          + 'put right.';
      SuppressibleMsgBox(Output, mbError, MB_OK, IDOK);
      Exit;
    end;
    SuppressibleMsgBox(Output, mbInformation, MB_OK, IDOK);
  end;
  RemoveOld;
end;

function GetCustomSetupExitCode: Integer;
begin
  if MoveFailed then
    Result := {#MoveFailedCode}
  else
    Result := 0;
end;

// Windows Settings > Apps runs UninstallString. /SILENT leaves out Inno's own question, and
// /ASK brings up the program's own window in its place. QuietUninstallString stays without /ASK.
procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then
    RegWriteStringValue(HKCU, '{#UninstallKey}', 'UninstallString',
      '"' + ExpandConstant('{uninstallexe}') + '" /SILENT /ASK');
end;

function Asked: Boolean;
var
  I: Integer;
begin
  Result := not UninstallSilent;
  for I := 1 to ParamCount do
    if CompareText(ParamStr(I), '/ASK') = 0 then
      Result := True;
end;

// Where the data is, asked of the program so that the rule is in one place.
function DataFolder: String;
var
  Output: String;
  First: Integer;
begin
  Result := '';
  if RunCli('settings', Output) and (Pos('Data folder: ', Output) = 1) then
  begin
    First := Pos(#13#10, Output);
    Result := Copy(Output, 14, First - 14);
  end;
end;

function Confirm: Boolean;
var
  Form: TSetupForm;
  Question, Folder: TNewStaticText;
  Box: TNewCheckBox;
  Yes, No: TNewButton;
begin
  Form := CreateCustomForm(ScaleX(440), ScaleY(170), False, False);
  try
    Form.Caption := 'Uninstall {#AppName}';

    Question := TNewStaticText.Create(Form);
    Question.Parent := Form;
    Question.SetBounds(ScaleX(16), ScaleY(16), Form.ClientWidth - ScaleX(32), ScaleY(17));
    Question.Caption := 'Remove {#AppName} from this computer?';

    Box := TNewCheckBox.Create(Form);
    Box.Parent := Form;
    Box.SetBounds(ScaleX(16), ScaleY(48), Form.ClientWidth - ScaleX(32), ScaleY(20));
    Box.Caption := 'Also delete my sketches and settings (moves them to the Recycle Bin)';
    Box.Checked := False;

    Folder := TNewStaticText.Create(Form);
    Folder.Parent := Form;
    Folder.AutoSize := False;
    Folder.WordWrap := True;
    Folder.SetBounds(ScaleX(34), ScaleY(72), Form.ClientWidth - ScaleX(50), ScaleY(48));
    Folder.Caption := DataFolder;
    if Folder.Caption = '' then
    begin
      Box.Enabled := False;
      Folder.Caption := '{#AppName} cannot say where they are, so they are kept.';
    end;

    Yes := TNewButton.Create(Form);
    Yes.Parent := Form;
    Yes.SetBounds(Form.ClientWidth - ScaleX(192), Form.ClientHeight - ScaleY(38), ScaleX(84), ScaleY(25));
    Yes.Caption := 'Uninstall';
    Yes.ModalResult := mrOk;

    No := TNewButton.Create(Form);
    No.Parent := Form;
    No.SetBounds(Form.ClientWidth - ScaleX(100), Form.ClientHeight - ScaleY(38), ScaleX(84), ScaleY(25));
    No.Caption := 'Cancel';
    No.ModalResult := mrCancel;
    No.Cancel := True;
    Form.ActiveControl := No;

    Result := Form.ShowModal = mrOk;
    DeleteData := Result and Box.Checked;
  finally
    Form.Free;
  end;
end;

// Asks first; only then closes the program, straight before the removal.
function InitializeUninstall: Boolean;
var
  Why: String;
  Code: Integer;
begin
  // Started by hand, Inno would ask its own question after this one, so start again without it.
  if not UninstallSilent
    and Exec(ExpandConstant('{uninstallexe}'), '/SILENT /ASK', '', SW_SHOW, ewNoWait, Code) then
  begin
    Result := False;
    Exit;
  end;
  Result := not Asked or Confirm;
  if Result then
  begin
    Why := ShutDown(CliPath, '{#AppName}');
    Result := Why = '';
    if not Result then
      SuppressibleMsgBox(Why, mbError, MB_OK, IDOK);
  end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Output: String;
begin
  // Before any file is removed, as the command program does the work.
  if (CurUninstallStep = usUninstall) and DeleteData and not RunCli('remove-data --yes', Output) then
    SuppressibleMsgBox('Your sketches and settings were not deleted. {#AppName} is still being '
      + 'removed.' + #13#10#13#10 + Output, mbError, MB_OK, IDOK);
end;
