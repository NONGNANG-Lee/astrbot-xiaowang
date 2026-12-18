#define AppVer "1.1.0"
#define EngineVer "4.30.5"
#define MyExe "AstrBotDesktop.exe"
[Setup]
AppId={{26A330FF-3C21-4BAA-BA31-0574A07682D2}
AppName=AstrBot 桌面版
AppVersion={#AppVer}
AppVerName=AstrBot 桌面版 {#AppVer}  /  AstrBot {#EngineVer}
AppPublisher=AstrBot Desktop Community Build
AppPublisherURL=https://github.com/AstrBotDevs/AstrBot
DefaultDirName={localappdata}\Programs\AstrBotDesktop
DefaultGroupName=AstrBot 桌面版
DisableProgramGroupPage=yes
DisableDirPage=no
AllowNetworkDrive=no
DisableReadyPage=no
UninstallDisplayName=AstrBot 桌面版
UninstallDisplayIcon={app}\{#MyExe}
OutputDir=..\..\outputs
OutputBaseFilename=AstrBotDesktop-{#AppVer}-win-x64-Setup
SetupIconFile=AstrBot.ico
PrivilegesRequired=lowest
ArchitecturesAllowed=x64os
ArchitecturesInstallIn64BitMode=x64os
MinVersion=10.0.19045
WizardStyle=modern dynamic
WizardSizePercent=110
SetupLogging=no
Compression=lzma2/fast
SolidCompression=yes
LZMAUseSeparateProcess=yes
LZMANumBlockThreads=3
LZMABlockSize=32768
DiskSpanning=no
VersionInfoVersion={#AppVer}.0
VersionInfoDescription=AstrBot Desktop - Windows x64
VersionInfoProductName=AstrBot Desktop
VersionInfoCompany=AstrBot Desktop Community Build
ShowLanguageDialog=no
CloseApplications=no
RestartApplications=no
UninstallLogMode=append
ChangesAssociations=no
AppMutex=Local\AstrBotDesktopRunning

[Languages]
Name: "zhcn"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "快捷方式"
Name: "autorun"; Description: "登录 Windows 后自动启动，在系统托盘运行"; GroupDescription: "开机自启"; Flags: unchecked

[Files]
Source: "build\tools\WebView2SetupX64.exe"; Flags: dontcopy nocompression
Source: "build\tools\VC_redist.x64.exe"; Flags: dontcopy nocompression
Source: "build\app\*"; DestDir: "{app}"; Excludes: "\data\*,\runtime\venv\*,\runtime\env\*,*\__pycache__\*,*.pyc,*.pyo,*.log,*.bak,\browsers\.links\*,\engine\.git\*"; Flags: ignoreversion recursesubdirs createallsubdirs solidbreak

[Icons]
Name: "{group}\AstrBot 桌面版"; Filename: "{app}\{#MyExe}"; WorkingDir: "{app}"
Name: "{group}\使用说明"; Filename: "{app}\使用说明.txt"
Name: "{autodesktop}\AstrBot 桌面版"; Filename: "{app}\{#MyExe}"; WorkingDir: "{app}"; Tasks: desktopicon

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "AstrBotDesktop"; ValueData: """{app}\{#MyExe}"" --tray"; Tasks: autorun; Flags: uninsdeletevalue
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: none; ValueName: "AstrBotDesktop"; Flags: uninsdeletevalue

[Run]
Filename: "{app}\{#MyExe}"; Description: "打开 AstrBot 桌面版"; Flags: nowait postinstall skipifsilent

[Code]
const
  WebViewKey = 'SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}';
  VcKey = 'SOFTWARE\Microsoft\VisualStudio\14.0\VC\Runtimes\x64';
  AutoKey = 'Software\Microsoft\Windows\CurrentVersion\Run';

procedure InitializeWizard;
begin
  if RegValueExists(HKCU, AutoKey, 'AstrBotDesktop') then
    WizardSelectTasks('autorun');
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if (CurStep = ssPostInstall) and not WizardIsTaskSelected('autorun') then
    RegDeleteValue(HKCU, AutoKey, 'AstrBotDesktop');
end;
function HasWebView: Boolean;
var
  Version: String;
begin
  Result := (RegQueryStringValue(HKLM32, WebViewKey, 'pv', Version)
      or RegQueryStringValue(HKCU, WebViewKey, 'pv', Version)) and
      (Version <> '') and (Version <> '0.0.0.0') and
      (StrToIntDef(Copy(Version,1,Pos('.',Version)-1),0) >= 109);
end;
function HasVC: Boolean;
var
  Installed, Major, Minor, Build: Cardinal;
begin
  Result := RegQueryDWordValue(HKLM64, VcKey, 'Installed', Installed) and (Installed = 1)
      and RegQueryDWordValue(HKLM64, VcKey, 'Major', Major)
      and RegQueryDWordValue(HKLM64, VcKey, 'Minor', Minor)
      and RegQueryDWordValue(HKLM64, VcKey, 'Bld', Build)
      and ((Major > 14) or ((Major = 14) and ((Minor > 44) or ((Minor = 44) and (Build >= 35211)))));
end;
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  ResultCode: Integer;
  NetRelease: Cardinal;
begin
  Result := '';
  if not RegQueryDWordValue(HKLM32, 'SOFTWARE\Microsoft\NET Framework Setup\NDP\v4\Full', 'Release', NetRelease)
     or (NetRelease < 528040) then begin
    Result := '本机需要 .NET Framework 4.8 或更高版本。请完成 Windows 更新后重试。';
    exit;
  end;
  if not HasWebView then begin
    ExtractTemporaryFile('WebView2SetupX64.exe');
    if not Exec(ExpandConstant('{tmp}\WebView2SetupX64.exe'), '/silent /install', '', SW_HIDE,
        ewWaitUntilTerminated, ResultCode) or not HasWebView then begin
      Result := 'Microsoft WebView2 运行时安装未完成，请修复 WebView2 后重试。';
      exit;
    end;
  end;
  if not HasVC then begin
    ExtractTemporaryFile('VC_redist.x64.exe');
    if not ShellExec('runas', ExpandConstant('{tmp}\VC_redist.x64.exe'), '/install /quiet /norestart',
      '', SW_HIDE, ewWaitUntilTerminated, ResultCode) or not HasVC then begin
      Result := 'Microsoft Visual C++ 运行时安装未完成，需要管理员同意安装该系统组件。';
      exit;
    end;
    if ResultCode = 3010 then NeedsRestart := True;
  end;
end;
