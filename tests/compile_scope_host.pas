{ SPDX-License-Identifier: Apache-2.0 }
{ Copyright (c) 2026 George Saliba <george.saliba@salitronic.com> }
{ Copyright (c) 2026 OpenAI }
{ OFFLINE host doubles only. No Altium, COM, UI, IPC or real design access. }
program ScopeHost;
{$mode delphi}{$H+}
uses SysUtils, Classes, fpjson, jsonparser;
type
  IServerDocument = class
    FileName, Memory: String;
    FModified, Refuse, RaiseSave, FailModifiedAfterSave, Written: Boolean;
    function GetModified: Boolean;
    property Modified: Boolean read GetModified write FModified;
    procedure SetModified(Value: Boolean);
    procedure DoFileSave(Format: String);
  end;
  IDocument = class
    Path: String;
    function DM_FullPath: String;
  end;
  IProject = class
    Path, Listed, CompiledNet: String;
    Docs: array of IDocument;
    Compiles: Integer;
    RaiseCompile, MetadataDirty, NativeNeeds: Boolean;
    function DM_ProjectFullPath: String;
    function DM_LogicalDocumentCount: Integer;
    function DM_LogicalDocuments(I: Integer): IDocument;
    function DM_NeedsCompile: Boolean;
    procedure DM_Compile;
  end;
  IWorkspace = class
    Projects: array of IProject;
    Focused, FreeProject: IProject;
    function DM_ProjectCount: Integer;
    function DM_Projects(I: Integer): IProject;
    function DM_FocusedProject: IProject;
    function DM_FreeDocumentsProject: IProject;
  end;
  TClient = class
    Docs: array of IServerDocument;
    function GetDocumentByPath(Path: String): IServerDocument;
  end;
var
  Client: TClient;
  Workspace: IWorkspace;
  A, B, LastCompiledProject: IProject;
  LastCompileTick: Cardinal;
  LastCompiledPath, CompileSaveReport, EditedDocs, EdRecord, EdPending: String;
  WriteSerial, CompiledAtSerial, EdNoteSerial, SavesHeld: Integer;
  HeldFiles: String;
  SavingOff, Running: Boolean;
  SaveCalls: TStringList;
  SavePassSeen, SkippedLibNames, SaveScope: String;
  SaveAttempts, LibsSkippedClean, CleanLeftAlone: Integer;
const COMPILE_CACHE_TTL_MS = 2000;

function GetWorkspace: IWorkspace; begin Result := Workspace; end;
function StringReplace(S, Old, New: String; Flags: Integer): String; overload;
begin Result := SysUtils.StringReplace(S, Old, New, [rfReplaceAll]); end;
function BoolToJsonStr(B: Boolean): String;
begin if B then Result := 'true' else Result := 'false'; end;
function EscapeJsonString(S: String): String;
var J: TJSONString;
begin J := TJSONString.Create(S); Result := J.AsJSON; J.Free;
  Result := Copy(Result, 2, Length(Result)-2); end;
function ExtractJsonValue(S, Key: String): String;
var J, V: TJSONData;
begin Result := ''; J := GetJSON(S); try
  V := TJSONObject(J).Find(Key); if V <> nil then
    if V.JSONType=jtBoolean then Result:=V.AsJSON else Result := V.AsString;
finally J.Free; end; end;
function JsonValueAnywhere(S, Key: String): String;
var J, V: TJSONData; I: Integer;
begin Result := ''; J := GetJSON(S); try
  if J is TJSONObject then begin
    V := TJSONObject(J).Find(Key); if V <> nil then begin
      if V.JSONType=jtBoolean then Result:=V.AsJSON else Result := V.AsString; Exit; end;
    for I := 0 to J.Count-1 do if J.Items[I] is TJSONObject then begin
      Result := JsonValueAnywhere(J.Items[I].AsJSON, Key); if Result <> '' then Exit;
    end;
  end;
finally J.Free; end; end;
function BuildSuccessResponse(Id, Data: String): String;
begin Result := '{"success":true,"data":'+Data+'}'; end;
function BuildErrorResponseDetailed(Id, Code, Msg, Details: String): String;
begin Result := '{"success":false,"error":{"code":"'+Code+'","message":"'
  +EscapeJsonString(Msg)+'","details":'+Details+'}}'; end;
function BuildErrorResponse(Id, Code, Msg: String): String;
begin Result := BuildErrorResponseDetailed(Id,Code,Msg,'null'); end;
function EdBodyOf(Store, Key: String): String;
begin if Pos(Chr(1)+Key+Chr(2),Store)>0 then Result:='record' else Result:=''; end;
procedure EdForget(Path, Op: String); begin end;
function CurrentFocusedDocPath(Dummy: Integer): String;
begin Result := B.Docs[0].Path; end;
function LoadTextFile(L: TStringList; P: String): Boolean;
begin Result := FileExists(P); if Result then L.LoadFromFile(P); end;
function LooksAbsolutePath(P: String): Boolean;
begin Result := (Copy(P,2,1)=':') or (Copy(P,1,2)='\\'); end;
function ProjectListedNames(P: IProject): String; begin Result:=P.Listed; end;
procedure IServerDocument.SetModified(Value: Boolean); begin Modified:=Value; end;
function IServerDocument.GetModified: Boolean;
begin
  if FailModifiedAfterSave and Written then begin
    FailModifiedAfterSave:=False;
    raise Exception.Create('synthetic unreadable dirty state after file write');
  end;
  Result:=FModified;
end;
procedure IServerDocument.DoFileSave(Format: String);
var S: TStringList;
begin
  SaveCalls.Add(FileName);
  if RaiseSave then raise Exception.Create('synthetic save exception');
  if Refuse then Exit;
  S:=TStringList.Create; try S.Text:=Memory; S.SaveToFile(FileName); finally S.Free; end;
  Modified:=False;
  Written:=True;
end;
function IDocument.DM_FullPath: String; begin Result:=Path; end;
function IProject.DM_ProjectFullPath: String; begin Result:=Path; end;
function IProject.DM_LogicalDocumentCount: Integer; begin Result:=Length(Docs); end;
function IProject.DM_LogicalDocuments(I: Integer): IDocument; begin Result:=Docs[I]; end;
function IProject.DM_NeedsCompile: Boolean; begin Result:=NativeNeeds; end;
procedure IProject.DM_Compile;
var S: TStringList; D: IServerDocument;
begin
  Inc(Compiles);
  if RaiseCompile then raise Exception.Create('synthetic compile exception');
  S:=TStringList.Create; try S.LoadFromFile(Docs[0].Path); CompiledNet:=Trim(S.Text); finally S.Free; end;
  if MetadataDirty then begin D:=Client.GetDocumentByPath(Docs[0].Path);
    D.Memory:=D.Memory+' COMPILE_METADATA'; D.Modified:=True; end;
end;
function IWorkspace.DM_ProjectCount: Integer; begin Result:=Length(Projects); end;
function IWorkspace.DM_Projects(I: Integer): IProject; begin Result:=Projects[I]; end;
function IWorkspace.DM_FocusedProject: IProject; begin Result:=Focused; end;
function IWorkspace.DM_FreeDocumentsProject: IProject; begin Result:=FreeProject; end;
function TClient.GetDocumentByPath(Path: String): IServerDocument;
var I: Integer;
begin Result:=nil; for I:=0 to High(Docs) do
  if SameText(ExpandFileName(Docs[I].FileName), ExpandFileName(Path)) then begin Result:=Docs[I]; Exit; end;
end;

{ INSERT_ACTUAL_ROUTINES }

function AddDoc(P: IProject; Path: String; Dirty: Boolean): IServerDocument;
var D: IDocument; N: Integer;
begin
  D:=IDocument.Create; D.Path:=Path;
  if P<>nil then begin N:=Length(P.Docs); SetLength(P.Docs,N+1); P.Docs[N]:=D; end;
  Result:=IServerDocument.Create; Result.FileName:=Path; Result.Modified:=Dirty;
  if Dirty then Result.Memory:='NEW_NET U1.1 R1.1' else Result.Memory:='CLEAN';
  N:=Length(Client.Docs); SetLength(Client.Docs,N+1); Client.Docs[N]:=Result;
end;
var
  Root, Scenario, Reply, Params, Fresh, Direct, C1, C2: String;
  AD, BD, FreeDoc, PCB, Clean, Second: IServerDocument;
begin
  Root:=ParamStr(1); Scenario:=ParamStr(2);
  Client:=TClient.Create; Workspace:=IWorkspace.Create; SaveCalls:=TStringList.Create;
  A:=IProject.Create; B:=IProject.Create;
  Workspace.FreeProject:=IProject.Create;
  A.Path:=Root+'\A\Twin.PrjPcb'; B.Path:=Root+'\B\Twin.PrjPcb';
  SetLength(Workspace.Projects,2); Workspace.Projects[0]:=A; Workspace.Projects[1]:=B;
  Workspace.Focused:=B; { B active while explicit A is requested }
  AD:=AddDoc(A,Root+'\A\Twin.SchDoc',True);
  Clean:=AddDoc(A,Root+'\A\Clean.SchDoc',False);
  Second:=AddDoc(A,Root+'\A\Second.SchDoc',False);
  PCB:=AddDoc(A,Root+'\A\Board.PcbDoc',True);
  BD:=AddDoc(B,Root+'\B\Twin.SchDoc',True);
  FreeDoc:=AddDoc(Workspace.FreeProject,Root+'\Free\Twin.SchDoc',True);
  AddDoc(nil,'Untitled.SchDoc',True);
  AddDoc(nil,A.Path,False); AddDoc(nil,B.Path,False);
  A.Listed:=ProjectMemberNames(A); B.Listed:=ProjectMemberNames(B);
  NoteDocEdited(AD.FileName); NoteDocEdited(BD.FileName);
  Params:='{"project_path":"'+EscapeJsonString(A.Path)+'","force_recompile":true}';
  if Scenario='clean' then begin AD.Modified:=False; ForgetDocEdited(AD.FileName); end;
  if Scenario='completely_clean' then begin AD.Modified:=False; PCB.Modified:=False; ForgetDocEdited(AD.FileName); end;
  if Scenario='journal_only' then AD.Modified:=False;
  if Scenario='save_off' then SavingOff:=True;
  if Scenario='clean_save_off' then begin SavingOff:=True; AD.Modified:=False; ForgetDocEdited(AD.FileName); end;
  if Scenario='refusal' then AD.Refuse:=True;
  if Scenario='exception' then AD.RaiseSave:=True;
  if Scenario='post_save_unreadable' then AD.FailModifiedAfterSave:=True;
  if Scenario='partial' then begin Second.Modified:=True; Second.Refuse:=True; end;
  if Scenario='metadata' then A.MetadataDirty:=True;
  if Scenario='compile_exception' then A.RaiseCompile:=True;
  if Scenario='unsaved_member' then A.Docs[0].Path:='Untitled.SchDoc';
  if Scenario='virtual_member' then begin
    SetLength(A.Docs,5); A.Docs[4]:=IDocument.Create; A.Docs[4].Path:='ActiveBOM.VirtualBOM'; end;
  if Scenario='shared_member' then begin SetLength(B.Docs,2); B.Docs[1]:=A.Docs[0]; end;
  if Scenario='missing' then Params:='{"project_path":"Z:\\missing.PrjPcb"}';
  if Scenario='ambiguous' then begin SetLength(Workspace.Projects,3); Workspace.Projects[2]:=A; end;
  if Scenario='basename' then Params:='{"project_path":"Twin.PrjPcb"}';
  if Scenario='no_project' then begin Workspace.Focused:=nil; Params:='{}'; end;
  if Scenario='project_dirty' then Client.GetDocumentByPath(A.Path).Modified:=True;
  if Scenario='target_alias' then Params:='{"project_path":"'+EscapeJsonString(Root+'\A\..\A\TWIN.PRJPCB')+'"}';
  if Scenario='read_only' then begin SmartCompile(A); Reply:='{"success":true}'; end
  else if Scenario='needs_compile' then begin
    AD.Modified:=False; PCB.Modified:=False; ForgetDocEdited(AD.FileName);
    SmartCompile(A); A.NativeNeeds:=True; SmartCompile(A); Reply:='{"success":true}'; end
  else if Scenario='global_save' then begin SaveAllDirty(0); Reply:='{"success":true}'; end
  else if Scenario='stop' then begin Running:=True; Reply:=App_StopServer('test'); end
  else if Scenario='implicit' then begin Reply:=ForceRecompileIfRequested(A,Params,'test');
    if Reply='' then Reply:='{"success":true}'; end
  else if Scenario='cache_b' then begin SmartCompile(B); Fresh:=Proj_GetCompileFreshness(Params,'test');
    SavingOff:=True; Reply:=Proj_ForceRecompile(Params,'test'); end
  else if Scenario='cache_a_b' then begin SmartCompile(B); Reply:=Proj_ForceRecompile(Params,'test');
    Fresh:=Proj_GetCompileFreshness('{"project_path":"'+EscapeJsonString(B.Path)+'"}','test'); end
  else Reply:=Proj_ForceRecompile(Params,'test');
  if Fresh='' then Fresh:=Proj_GetCompileFreshness(Params,'test');
  C1:=CanonicalFullPath('c:/Proj/A/../B/Twin.SchDoc');
  C2:=CanonicalFullPath('\\server\share\A\..\Twin.SchDoc');
  WriteLn(Reply);
  WriteLn('{"saves":'+IntToStr(SaveCalls.Count)+',"a_compiles":'+IntToStr(A.Compiles)
    +',"b_compiles":'+IntToStr(B.Compiles)+',"b_dirty":'+BoolToJsonStr(BD.Modified)
    +',"free_dirty":'+BoolToJsonStr(FreeDoc.Modified)+',"pcb_dirty":'+BoolToJsonStr(PCB.Modified)
    +',"b_record":'+BoolToJsonStr(DocWasEdited(BD.FileName))
    +',"a_record":'+BoolToJsonStr(DocWasEdited(AD.FileName))
    +',"a_dirty":'+BoolToJsonStr(AD.Modified)+',"compiled_net":"'+EscapeJsonString(A.CompiledNet)
    +'","cache_path":"'+EscapeJsonString(LastCompiledPath)+'","freshness":'+Fresh
    +',"canonical_drive":"'+EscapeJsonString(C1)+'","canonical_unc":"'+EscapeJsonString(C2)+'"}');
  if CompileSaveReport<>'' then WriteLn(CompileSaveReport);
end.
