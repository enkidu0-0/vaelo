; Inno Setup script for the Vaelo Windows installer. Built by CI (.github/workflows/windows.yml):
;   iscc /DAppVersion=0.1.0 /DWinFspMsi=winfsp-2.0.xxxxx.msi tools\windows\vaelo.iss
; Input : dist\Vaelo\            (PyInstaller output, tools/build_windows.py)
;         tools\windows\redist\  (the WinFsp installer, downloaded by CI from the WinFsp project's own releases)
; Output: dist\Vaelo-Setup-<version>.exe
#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#ifndef WinFspMsi
  #define WinFspMsi "winfsp.msi"
#endif

[Setup]
AppId={{6E0A8C54-3D52-4B53-9C0B-5A7B5B1E2F71}
AppName=Vaelo
AppVersion={#AppVersion}
AppPublisher=Enkidu
AppPublisherURL=https://github.com/enkidu0-0/vaelo
AppSupportURL=https://github.com/enkidu0-0/vaelo/issues
DefaultDirName={autopf}\Vaelo
DefaultGroupName=Vaelo
DisableProgramGroupPage=yes
OutputDir=..\..\dist
OutputBaseFilename=Vaelo-Setup-{#AppVersion}
SetupIconFile=..\..\build\windows\vaelo.ico
UninstallDisplayIcon={app}\Vaelo.exe
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=admin
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
LicenseFile=..\..\LICENSE
CloseApplications=no

[Tasks]
Name: "desktopicon"; Description: "Add a Vaelo shortcut to the desktop"; Flags: unchecked

[Files]
Source: "..\..\dist\Vaelo\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion createallsubdirs
Source: "redist\{#WinFspMsi}"; DestDir: "{app}\redist"; Flags: ignoreversion

[Icons]
Name: "{group}\Vaelo"; Filename: "{app}\Vaelo.exe"
Name: "{group}\Uninstall Vaelo"; Filename: "{uninstallexe}"
Name: "{autodesktop}\Vaelo"; Filename: "{app}\Vaelo.exe"; Tasks: desktopicon

[Run]
; WinFsp is the small system driver that shows the drive in Explorer (free, open source). Skipped when it is already there.
Filename: "msiexec.exe"; Parameters: "/i ""{app}\redist\{#WinFspMsi}"" /qn /norestart"; StatusMsg: "Installing the drive component (WinFsp)..."; Flags: runhidden waituntilterminated; Check: NeedsWinFsp
; Start Vaelo as the normal user (not as the elevated installer), so its login and settings belong to the right person.
Filename: "{app}\Vaelo.exe"; Description: "Open Vaelo"; Flags: nowait postinstall skipifsilent runasoriginaluser

[UninstallRun]
; Ends the drive cleanly (it makes its last backup first) and removes start-at-login. Files in Telegram are never touched.
Filename: "{app}\Vaelo.exe"; Parameters: "cli service remove"; Flags: runhidden waituntilterminated; RunOnceId: "StopVaelo"

[Code]
function NeedsWinFsp(): Boolean;
begin
  Result := not (RegKeyExists(HKLM32, 'SOFTWARE\WinFsp') or RegKeyExists(HKLM64, 'SOFTWARE\WinFsp'));
end;

{ An update over a running Vaelo: stop it cleanly first, instead of cutting it off in the middle of a backup. }
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Code: Integer;
begin
  if FileExists(ExpandConstant('{app}\Vaelo.exe')) then
    Exec(ExpandConstant('{app}\Vaelo.exe'), 'cli service remove', '', SW_HIDE, ewWaitUntilTerminated, Code);
  Result := '';
end;
