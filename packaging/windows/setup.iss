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

[Code]
const
  BusyMessage = 'Sodus is still running or its files are locked. Let tasks finish, close connected tools, run "sodus down" and close the Sodus window. Then retry.';

function Available(const Filename: String): Boolean;
var
  Probe: TFileStream;
begin
  Result := True;
  if not FileExists(Filename) then Exit;
  try
    Probe := TFileStream.Create(Filename, fmOpenReadWrite or fmShareExclusive);
    Probe.Free;
  except
    Result := False;
  end;
end;

function RuntimeAvailable: Boolean;
begin
  Result := Available(ExpandConstant('{app}\runtime\python.exe')) and
            Available(ExpandConstant('{app}\runtime\pythonw.exe'));
end;

function ExistingFiles(const Folder: String): Boolean;
var
  Entry: TFindRec;
begin
  Result := False;
  if FindFirst(AddBackslash(Folder) + '*', Entry) then
  try
    repeat
      if (Entry.Name <> '.') and (Entry.Name <> '..') then
      begin
        Result := True;
        Break;
      end;
    until not FindNext(Entry);
  finally
    FindClose(Entry);
  end;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := '';
  if ExistingFiles(ExpandConstant('{app}')) and
     not (FileExists(ExpandConstant('{app}\sodus.cmd')) and
          FileExists(ExpandConstant('{app}\sodus-shell.cmd')) and
          FileExists(ExpandConstant('{app}\runtime\python.exe')) and
          FileExists(ExpandConstant('{app}\runtime\sodus\__init__.py'))) then
    Result := 'Choose an empty folder or your previous Sodus installation. Existing files will not be overwritten.'
  else if not RuntimeAvailable then
    Result := BusyMessage;
end;

function InitializeUninstall: Boolean;
begin
  Result := RuntimeAvailable;
  if not Result then
    SuppressibleMsgBox(BusyMessage, mbError, MB_OK, IDOK);
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  Filename, Digest: String;
begin
  if CurStep <> ssPostInstall then Exit;
  { Only retire the two known preview modules, accepting both Git line endings. }
  Filename := ExpandConstant('{app}\runtime\sodus\desk.py');
  if not FileExists(Filename) then Exit;
  Digest := Lowercase(GetSHA256OfFile(Filename));
  if (Digest = '84269ac54bad0303277506990c7d190cbea01523f38368551047202d8ce463a9') or
     (Digest = '2c90c7eda0f35673ac9df0197774cc9d4904de64d7ea49c0720def9535b34908') or
     (Digest = 'ed67c46eaddf999383288e49e78af853b92722c2d2eadfb099ec54ba5a5e5974') or
     (Digest = '743013ae6fa0352142e25c15b7eed526524942a0c3c929f554f99cd58058484c') then
    if not DeleteFile(Filename) then Log('Could not retire preview desk.py');
end;
