; Inno Setup 6 script for 圖文拆剪師：簡報 × PDF 秒改工坊
; Built by packaging\build_release.ps1 (pass /DAppVersion=x.y.z /DSourceDir=... /DOutputDir=...)

#ifndef AppVersion
  #define AppVersion "1.0.0"
#endif
#ifndef SourceDir
  #error SourceDir (PyInstaller dist\SlideCutStudio folder) must be defined
#endif
#ifndef OutputDir
  #define OutputDir "."
#endif

#define AppName "圖文拆剪師"
#define AppFullName "圖文拆剪師：簡報 × PDF 秒改工坊"
#define AppExe "SlideCutStudio.exe"

[Setup]
AppId={{6F3C1B8E-5A2D-4E7B-9C41-2D8A7E5F0B13}
AppName={#AppFullName}
AppVersion={#AppVersion}
AppVerName={#AppFullName} {#AppVersion}
AppPublisher=linyuchi58
DefaultDirName={localappdata}\Programs\SlideCutStudio
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir={#OutputDir}
OutputBaseFilename=SlideCutStudio-Setup-{#AppVersion}
SetupIconFile=app.ico
UninstallDisplayIcon={app}\{#AppExe}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0

[Languages]
Name: "default"; MessagesFile: "compiler:Default.isl"

[Messages]
SetupAppTitle=安裝程式
SetupWindowTitle=安裝 - %1
WelcomeLabel1=歡迎安裝 [name]
WelcomeLabel2=這個程式會在您的電腦安裝 [name/ver]。%n%n安裝時不需要系統管理員權限，也不需要另外安裝 Python。%n%n請按「下一步」繼續。
ButtonBack=< 上一步(&B)
ButtonNext=下一步(&N) >
ButtonInstall=安裝(&I)
ButtonCancel=取消
ButtonFinish=完成(&F)
ButtonBrowse=瀏覽(&R)...
SelectDirLabel3=安裝程式會把 [name] 安裝到下列資料夾。
SelectDirBrowseLabel=請按「下一步」繼續；若要選擇其他資料夾，請按「瀏覽」。
SelectTasksLabel2=請選擇安裝時要額外執行的工作，然後按「下一步」。
ReadyLabel1=安裝程式已準備好安裝 [name]。
ReadyLabel2a=請按「安裝」開始安裝，或按「上一步」檢查設定。
InstallingLabel=正在安裝 [name]，請稍候...
FinishedHeadingLabel=[name] 安裝完成
FinishedLabel=[name] 已安裝完成，可從桌面或開始功能表的捷徑啟動。
FinishedLabelNoIcons=[name] 已安裝完成。
ExitSetupTitle=結束安裝
ExitSetupMessage=安裝尚未完成，確定要結束嗎？
WizardSelectDir=選擇安裝位置
WizardSelectTasks=選擇額外工作
WizardReady=準備安裝
WizardInstalling=安裝中
RunEntryExec=啟動 %1

[Tasks]
Name: "desktopicon"; Description: "建立桌面捷徑"; GroupDescription: "捷徑："

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExe}"; WorkingDir: "{app}"
Name: "{group}\開啟工作資料夾"; Filename: "{localappdata}\SlideCutStudio\workspace"
Name: "{group}\解除安裝 {#AppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; WorkingDir: "{app}"; Tasks: desktopicon

[Dirs]
Name: "{localappdata}\SlideCutStudio\workspace"

[Run]
Filename: "{app}\{#AppExe}"; Description: "立即啟動 {#AppName}"; Flags: nowait postinstall skipifsilent

; User projects in %LOCALAPPDATA%\SlideCutStudio are intentionally kept on uninstall.
