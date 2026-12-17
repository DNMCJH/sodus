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
UninstallDisplayIcon={app}\runtime\share\sodus\branding\sodus-favicon.ico
WizardStyle=modern

[Files]
Source: "{#Payload}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{userprograms}\Sodus\Sodus"; Filename: "{app}\runtime\pythonw.exe"; Parameters: "-I -B -m sodus setup --open"; IconFilename: "{app}\runtime\share\sodus\branding\sodus-favicon.ico"; WorkingDir: "{app}"
Name: "{userprograms}\Sodus\Sodus CLI"; Filename: "{cmd}"; Parameters: "/D /K sodus-shell.cmd"; WorkingDir: "{app}"
