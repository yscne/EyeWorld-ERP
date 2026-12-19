; The one setup file for every computer, for new installs and updates (Inno Setup 6).
;   iscc /DAppVersion=2.24.0 windows\setup.iss
; It expects dist\OptiFlow (the server), windows\app\bin\Release\net48 (the app window)
; and build\MicrosoftEdgeWebview2Setup.exe.

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#define AppName "Silvan Eye World"

[Setup]
AppId={{6C0D2B0E-6B1A-4B7C-9C0B-2F5B7D0E51A4}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher=Silvan Eye World
VersionInfoVersion={#AppVersion}
DefaultDirName={autopf}\SilvanEyeWorld
DisableDirPage=yes
DisableProgramGroupPage=yes
DisableWelcomePage=no
PrivilegesRequired=admin
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.18362
OutputDir=..\release
OutputBaseFilename=SilvanEyeWorld-Setup-{#AppVersion}
SetupIconFile=..\optiflow\static\silvan-logo.ico
UninstallDisplayIcon={app}\SilvanEyeWorld.exe
UninstallDisplayName={#AppName}
WizardStyle=modern
Compression=lzma2
SolidCompression=yes
CloseApplications=force
CloseApplicationsFilter=SilvanEyeWorld.exe
RestartApplications=no
SetupLogging=yes

[InstallDelete]
; files of an earlier version that the new one no longer has
Type: filesandordirs; Name: "{app}\server"

[Files]
Source: "..\windows\app\bin\Release\net48\*"; DestDir: "{app}"; Excludes: "*.WinForms.dll,\runtimes\win-x86,\runtimes\win-arm64"; Flags: recursesubdirs ignoreversion
Source: "..\dist\OptiFlow\*"; DestDir: "{app}\server"; Flags: recursesubdirs ignoreversion
Source: "background.ps1"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\build\MicrosoftEdgeWebview2Setup.exe"; DestDir: "{tmp}"; Flags: deleteafterinstall

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\SilvanEyeWorld.exe"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\SilvanEyeWorld.exe"

[Run]
Filename: "{tmp}\MicrosoftEdgeWebview2Setup.exe"; Parameters: "/silent /install"; StatusMsg: "Installing Microsoft Edge WebView2..."; Check: NeedsWebView2
Filename: "{app}\SilvanEyeWorld.exe"; Description: "Open {#AppName}"; Flags: postinstall nowait skipifsilent runasoriginaluser
; the app's own "Update" button (windows\app\Updater.cs) runs setup with /REOPEN=1
Filename: "{app}\SilvanEyeWorld.exe"; Flags: nowait runasoriginaluser; Check: Reopen

[UninstallRun]
Filename: "{sys}\WindowsPowerShell\v1.0\powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{app}\background.ps1"" -Do Remove"; Flags: runhidden; RunOnceId: "Background"

[Code]
var
  ChoicePage: TInputOptionWizardPage;
  FolderPage: TInputDirWizardPage;
  HadData, Failed: Boolean;

function Reopen: Boolean;
begin
  Result := ExpandConstant('{param:REOPEN|0}') = '1';
end;

function Home: String;
begin
  Result := ExpandConstant('{commonappdata}\SilvanEyeWorld');
end;

function HasDatabase(Folder: String): Boolean;
var
  Found: TFindRec;
begin
  Result := FindFirst(AddBackslash(Folder) + 'data\*.db', Found);
  if Result then FindClose(Found);
end;

function ReadText(FileName: String): String;
var
  Text: AnsiString;
begin
  Result := '';
  if LoadStringFromFile(FileName, Text) then Result := Trim(String(Text));
end;

{ Runs one step of background.ps1. Text is what it found, or why it failed. }
function Background(Step, More: String; var Text: String): Boolean;
var
  Code: Integer;
  Answer: String;
begin
  ExtractTemporaryFile('background.ps1');
  Answer := ExpandConstant('{tmp}\background.txt');
  DeleteFile(Answer);
  Result := Exec(ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe'),
    '-NoProfile -ExecutionPolicy Bypass -File "' + ExpandConstant('{tmp}\background.ps1') + '" -Do ' + Step +
    ' -Out "' + Answer + '" ' + More, '', SW_HIDE, ewWaitUntilTerminated, Code) and (Code = 0);
  Text := ReadText(Answer);
  if (not Result) and (Text = '') then Text := 'Step "' + Step + '" failed.';
  Log('background ' + Step + ': ' + Text);
end;

{ Runs one of the server program's setup steps (see _maintenance in run_optiflow.py). }
function Server(Parameters: String; var Text: String): Boolean;
var
  Code: Integer;
begin
  DeleteFile(Home + '\logs\setup-result.txt');
  Result := Exec(ExpandConstant('{app}\server\OptiFlow.exe'), '--home "' + Home + '" ' + Parameters, '',
    SW_HIDE, ewWaitUntilTerminated, Code) and (Code = 0);
  Text := ReadText(Home + '\logs\setup-result.txt');
  if (not Result) and (Text = '') then Text := 'The program could not be run.';
  Log('server ' + Parameters + ': ' + Text);
end;

function NeedsWebView2: Boolean;
var
  Version: String;
  Key: String;
begin
  Key := 'Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}';
  Result := not ((RegQueryStringValue(HKLM32, 'SOFTWARE\' + Key, 'pv', Version) or
                  RegQueryStringValue(HKCU, 'Software\' + Key, 'pv', Version)) and
                 (Version <> '') and (Version <> '0.0.0.0'));
end;

procedure InitializeWizard;
var
  Old: String;
begin
  HadData := HasDatabase(Home);
  ChoicePage := CreateInputOptionPage(wpWelcome, 'Data from the earlier version',
    'Has Silvan Eye World been used on this computer before?',
    'Setup can bring the data of the earlier version (the folder with start.bat) into the new one. ' +
    'The earlier folder is kept as it is.', True, False);
  ChoicePage.Add('Yes, bring its data along');
  ChoicePage.Add('No, this computer starts new');
  FolderPage := CreateInputDirPage(ChoicePage.ID, 'Folder of the earlier version',
    'Where is the earlier version?', 'Choose the folder that holds OptiFlow.exe and the data folder.', False, '');
  FolderPage.Add('');
  if HadData then Exit;
  Old := ExpandConstant('{param:CARRYOVER|}');
  if Old = '' then
    if not Background('FindOld', '', Old) then Old := '';
  FolderPage.Values[0] := Old;
  if Old <> '' then ChoicePage.SelectedValueIndex := 0 else ChoicePage.SelectedValueIndex := 1;
end;

function OldFolder: String;
begin
  if HadData or (ChoicePage.SelectedValueIndex <> 0) then Result := ''
  else Result := RemoveBackslashUnlessRoot(FolderPage.Values[0]);
end;

function ShouldSkipPage(PageID: Integer): Boolean;
begin
  Result := ((PageID = ChoicePage.ID) and HadData) or
            ((PageID = FolderPage.ID) and (HadData or (ChoicePage.SelectedValueIndex <> 0)));
end;

function NextButtonClick(CurPageID: Integer): Boolean;
begin
  Result := True;
  if (CurPageID = FolderPage.ID) and not HasDatabase(FolderPage.Values[0]) then
  begin
    SuppressibleMsgBox('There is no Silvan Eye World data in this folder. Choose the folder that holds OptiFlow.exe and a folder named "data".',
      mbError, MB_OK, IDOK);
    Result := False;
  end;
end;

function UpdateReadyMemo(Space, NewLine, MemoUserInfoInfo, MemoDirInfo, MemoTypeInfo, MemoComponentsInfo, MemoGroupInfo, MemoTasksInfo: String): String;
begin
  if HadData then Result := 'Update Silvan Eye World. The data on this computer stays, and is backed up first.'
  else if OldFolder <> '' then Result := 'Install Silvan Eye World and bring the data from:' + NewLine + Space + OldFolder
  else Result := 'Install Silvan Eye World as a new computer, without data.';
  Result := Result + NewLine + NewLine + 'It starts by itself with Windows.';
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Text: String;
begin
  Result := '';
  if HadData and FileExists(ExpandConstant('{app}\server\OptiFlow.exe')) then
    if not Server('--before-update', Text) then
    begin
      Result := 'The data could not be backed up, so nothing was changed. ' + Text;
      Exit;
    end;
  if not Background('Stop', '', Text) then
  begin
    Result := Text;
    Background('StartOld', '', Text);
  end;
end;

procedure Problem(Text: String);
begin
  Failed := True;
  SuppressibleMsgBox(Text, mbCriticalError, MB_OK, IDOK);
end;

{ The company's data: only Windows itself and administrators may open the files. }
procedure ProtectHome;
var
  Code: Integer;
begin
  ForceDirectories(Home);
  if not (Exec(ExpandConstant('{sys}\icacls.exe'), '"' + Home + '" /setowner *S-1-5-32-544', '', SW_HIDE, ewWaitUntilTerminated, Code) and (Code = 0) and
          Exec(ExpandConstant('{sys}\icacls.exe'), '"' + Home + '" /inheritance:r /grant:r *S-1-5-18:(OI)(CI)F *S-1-5-32-544:(OI)(CI)F',
               '', SW_HIDE, ewWaitUntilTerminated, Code) and (Code = 0)) then
    Log('could not limit who may open ' + Home);
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  Text: String;
begin
  if CurStep <> ssPostInstall then Exit;
  WizardForm.StatusLabel.Caption := 'Setting up the data...';
  ProtectHome;
  if OldFolder <> '' then
    if not Server('--carry-over "' + OldFolder + '"', Text) then
    begin
      Background('StartOld', '', Text);
      Problem('The data of the earlier version could not be brought over:' + #13#10 + ReadText(Home + '\logs\setup-result.txt') + #13#10#13#10 +
        'Nothing in the earlier version was changed and you can keep using it. Run this setup again to try again.');
      Exit;
    end;
  WizardForm.StatusLabel.Caption := 'Starting Silvan Eye World...';
  if not Background('Register', '-Exe "' + ExpandConstant('{app}\server\OptiFlow.exe') + '" -Data "' + Home + '"', Text) then
    Problem(Text);
end;

{ lets an unattended install notice that something went wrong }
function GetCustomSetupExitCode: Integer;
begin
  if Failed then Result := 20 else Result := 0;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usPostUninstall then
    SuppressibleMsgBox('Silvan Eye World was removed. The company''s data was kept in ' + Home + '.', mbInformation, MB_OK, IDOK);
end;
