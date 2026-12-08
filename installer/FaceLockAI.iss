; FaceLock AI - Official Windows x64 Setup Script (Inno Setup 6)
#define MyAppName "FaceLock AI"
#define MyAppVersion "1.4.0"
#define MyAppPublisher "mamungthoi-ctrl"
#define MyAppURL "https://github.com/mamungthoi-ctrl/FaceLock-AI"
#define MyAppExeName "FaceLockAI.exe"

[Setup]
AppId={{B8E34A19-2D6F-47C8-A512-90F4E2B61C77}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}
AppUpdatesURL={#MyAppURL}/releases
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
AllowNoIcons=yes
InfoBeforeFile=README_SHARE.txt
PrivilegesRequired=admin
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\release
OutputBaseFilename=FaceLockAI_Setup_v1.4.0
SetupIconFile=facelock.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
UninstallDisplayName={#MyAppName}
Compression=lzma2/normal
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes
RestartApplications=no
DisableProgramGroupPage=yes

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a Desktop shortcut (Tao bieu tuong ngoai Desktop)"; GroupDescription: "Shortcuts:"
Name: "autostart"; Description: "Start silently with Windows on boot (Tu khoi dong ngam cung Windows)"; GroupDescription: "Startup & Integration:"
Name: "winlogon"; Description: "Integrate Face ID into Windows Lock Screen Win+L & Cold Boot (Tich hop mo khoa Win+L)"; GroupDescription: "Startup & Integration:"

[Dirs]
; Shared writable data dir accessible by BOTH regular logged-in user and NT AUTHORITY\SYSTEM!
Name: "{commonappdata}\FaceLockAI"; Permissions: users-modify

[Files]
Source: "..\dist\FaceLockAI\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "README_SHARE.txt"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\{#MyAppExeName}"
Name: "{autoprograms}\Huong dan su dung {#MyAppName}"; Filename: "{app}\README_SHARE.txt"
Name: "{autoprograms}\Uninstall {#MyAppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "FaceLockAI"; ValueData: """{app}\{#MyAppExeName}"" --startup"; Flags: uninsdeletevalue; Tasks: autostart

[Run]
Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File ""{app}\credential_provider\scripts\setup_winlogon_service.ps1"" -InstallDir ""{app}"""; StatusMsg: "Setting up Windows Lock Screen (Win+L) FaceID Service..."; Flags: runhidden waituntilterminated; Tasks: winlogon
Filename: "{app}\{#MyAppExeName}"; Description: "Launch FaceLock AI now to enroll your face (Mo FaceLock AI ngay)"; Flags: nowait postinstall skipifsilent runasoriginaluser

[UninstallRun]
Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File ""{app}\credential_provider\scripts\remove_winlogon_service.ps1"""; RunOnceId: "FaceLockRemoveWinLogon"; Flags: runhidden waituntilterminated

[UninstallDelete]
Type: filesandordirs; Name: "{commonappdata}\FaceLockAI\logs"
