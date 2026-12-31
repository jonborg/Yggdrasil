#define AppName "Yggdrasil"
#define AppVersion "2.0.0"

[Setup]
AppId={{A794BA60-35B3-4ED5-8CA3-173B3FBFC15F}
AppName={#AppName}
AppVersion={#AppVersion}
DefaultDirName={localappdata}\Programs\{#AppName}
DefaultGroupName={#AppName}
OutputDir=..\dist
OutputBaseFilename=Yggdrasil-Setup
UninstallDisplayIcon={app}\Yggdrasil.exe
PrivilegesRequired=lowest
ArchitecturesInstallIn64BitMode=x64
Compression=lzma2
SolidCompression=yes
WizardStyle=modern

[Files]
Source: "..\dist\Yggdrasil\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\Yggdrasil"; Filename: "{app}\Yggdrasil.exe"
Name: "{autodesktop}\Yggdrasil"; Filename: "{app}\Yggdrasil.exe"; Tasks: desktopicon

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Additional shortcuts:"

[Run]
Filename: "{app}\Yggdrasil.exe"; Description: "Launch Yggdrasil"; Flags: nowait postinstall skipifsilent

