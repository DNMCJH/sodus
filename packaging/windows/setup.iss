[Setup]
AppId=Sodus.DNMCJH
AppName=Sodus
AppVersion={#Version}
AppPublisher=DNMCJH
AppPublisherURL=https://github.com/DNMCJH/sodus
DefaultDirName={localappdata}\Programs\Sodus
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputBaseFilename=Sodus-{#Version}-windows-x64-setup
Compression=lzma2
SolidCompression=yes
DisableProgramGroupPage=yes
CloseApplications=no
RestartApplications=no
UninstallDisplayName=Sodus {#Version}
WizardStyle=modern

[Files]
Source: "{#Payload}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{userprograms}\Sodus\Sodus"; Filename: "{cmd}"; Parameters: "/D /K ""set ""PATH={app};%PATH%"" && sodus --help"""; WorkingDir: "{userprofile}"
