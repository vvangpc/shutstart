; Inno Setup script for ShutStart.
; Compiled in CI by: ISCC.exe installer\setup.iss
; Output: dist\ShutStart-Setup.exe

#define MyAppName "ShutStart"
#define MyAppPublisher "ShutStart"
#define MyAppExeName "ShutStart.exe"
#define RustBinary "..\target\release\" + MyAppExeName
#define MyAppVersion GetStringFileInfo(AddBackslash(SourcePath) + RustBinary, "ProductVersion")
#if MyAppVersion == ""
  #error Build the Rust release executable with embedded version information before packaging.
#endif

[Setup]
AppId={{B7E2A0F1-9F2B-4F5A-9B6C-5C9D3E1B7A21}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
VersionInfoVersion={#MyAppVersion}
DefaultDirName={localappdata}\Programs\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
OutputBaseFilename=ShutStart-Setup
OutputDir=..\dist
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
UninstallDisplayName={#MyAppName}
UninstallDisplayIcon={app}\{#MyAppExeName}
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=force
RestartApplications=no
SetupIconFile=..\assets\icon.ico

[Languages]
Name: "chinesesimp"; MessagesFile: "ChineseSimplified.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "附加快捷方式:"; Flags: unchecked

[Files]
Source: "{#RustBinary}"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{group}\{#MyAppName} 设置"; Filename: "{app}\{#MyAppExeName}"; Parameters: "--settings"
Name: "{group}\卸载 {#MyAppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Registry]
; Clean up the HKCU\Run value on uninstall so we don't leave a dangling autostart entry.
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; \
  ValueType: none; ValueName: "ShutStart"; Flags: uninsdeletevalue

[Run]
; Let Windows handle any elevation required by this executable's compatibility settings.
Filename: "{app}\{#MyAppExeName}"; Parameters: "--settings"; \
  Description: "立即配置 {#MyAppName}"; Flags: shellexec postinstall skipifsilent

[UninstallRun]
; Keep the old ID so an upgrade supersedes the earlier image-name-wide taskkill.
Filename: "{sys}\WindowsPowerShell\v1.0\powershell.exe"; Parameters: "{code:CloseInstalledAppParams}"; WorkingDir: "{app}"; Flags: runhidden 64bit; RunOnceId: "KillShutStart"
; Best-effort: remove the scheduled logon task. Deleting a /rl highest task needs
; admin; if the uninstaller runs as a normal user this will silently fail and the
; user must remove it via Task Scheduler. The README documents that.
Filename: "{sys}\schtasks.exe"; Parameters: "/delete /tn ""\ShutStart\ShutStart Logon"" /f"; Flags: runhidden; RunOnceId: "DelShutStartTask"

[Code]
var
  OldRuntime: String;

function CloseInstalledAppParams(Param: String): String;
begin
  { WorkingDir supplies the install directory as data, including paths with
    spaces or shell metacharacters. Pin the process identity before checking its image. }
  Result := '-NoProfile -NoLogo -NonInteractive -Command "' +
    '$target = [IO.Path]::Combine([Environment]::CurrentDirectory, ''{#MyAppExeName}''); ' +
    '$session = [Diagnostics.Process]::GetCurrentProcess().SessionId; ' +
    'foreach ($p in [Diagnostics.Process]::GetProcessesByName(''{#MyAppName}'')) { ' +
      'try { ' +
        'if ($p.SessionId -ne $session) { continue }; ' +
        '$null = $p.Handle; ' +
        'if (![string]::Equals($p.MainModule.FileName, $target, [StringComparison]::OrdinalIgnoreCase)) { continue }; ' +
        'if ($p.CloseMainWindow() -and $p.WaitForExit(3000)) { continue }; ' +
        'if (!$p.HasExited) { $p.Kill(); $null = $p.WaitForExit(3000) } ' +
      '} catch { [Console]::Error.WriteLine($_.Exception.Message) } finally { $p.Dispose() } ' +
    '}"';
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  Candidate: String;
begin
  if CurStep = ssInstall then begin
    Candidate := ExpandConstant('{app}\_internal');
    if FileExists(ExpandConstant('{app}\{#MyAppExeName}')) and
       FileExists(Candidate + '\base_library.zip') and
       FileExists(Candidate + '\python311.dll') and
       DirExists(Candidate + '\PyQt5') then
      OldRuntime := Candidate;
  end else if (CurStep = ssPostInstall) and (OldRuntime <> '') then begin
    if not DelTree(OldRuntime, True, True, True) then
      Log('Some legacy runtime files are still in use: ' + OldRuntime);
  end;
end;
