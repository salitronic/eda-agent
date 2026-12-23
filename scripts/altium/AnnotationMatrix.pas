{ SPDX-License-Identifier: Apache-2.0                                   }
{ Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>       }
{ Copyright (c) 2026 Vincent Himpe <vincent.himpe@gmail.com>            }
{..............................................................................}
{ AnnotationMatrix.pas - every placed part's designator across a project, read }
{ in one call and written back by sheet + place (docs/ROWS_CONTRACT.md, the   }
{ rows kind project/part), and the annotation_matrix.* commands built on it.  }
{                                                                              }
{ The bridge does not annotate: it reads the annotation state and writes the  }
{ designators the caller worked out. No annotation process, no dialog.       }
{                                                                              }
{ READ: an open sheet from the sheet itself; a sheet that is not open from    }
{ the project's compiled model (DM_LogicalDocuments -> DM_Components ->       }
{ DM_SubParts), without loading it. MEASURED (AD 26.12, 2026-12-01): the      }
{ model equals the sheet iterator field for field on an unchanged sheet, in   }
{ the same internal units, and DM_UniqueId reads '$$$\' + the part's own id; }
{ but for an OPEN sheet it can hold an earlier compile (parts placed by      }
{ script missing after DM_Compile). Unannotated U? sub-parts are separate    }
{ components. One row per placed sub-part.                                   }
{                                                                              }
{ THE ID is the sheet's full path, an @, and the part's place: 'path@x,y'     }
{ (internal units). Two parts never sit at one place on a sheet, a designator }
{ is the thing being changed, and a unique id repeats on a sheet copied as a  }
{ file: the place is the key. A swap needs no temporary names.               }
{                                                                              }
{ WRITE: per sheet named by the rows, the sheet is loaded when it is not      }
{ (SchDocByPathLoading: no tab, the focused project kept) and walked once per }
{ pass. Pass 1 finds every row's part (none, or two at one place, refuses),  }
{ compares the guards and the locks; pass 2 writes in one edit per sheet,     }
{ skips a row already as asked, reads every written field back. Nothing is   }
{ saved: the reply names the sheets changed.                                 }
{                                                                              }
{ LOCKS: a row that changes a LOCKED designator is refused unless the same    }
{ row writes locked too (the table decides), or the request says             }
{ ignore_locks=true. The same for part on a part whose part id is locked.    }
{..............................................................................}

{ The field table of project/part. }
Function AmxSpec(Dummy : Integer) : String;
Begin
    Result := 'id:s:r|sheet:s:r|x:l:r|y:l:r|designator:s:w|locked:b:w|part:i:w'
        + '|part_locked:b:w|part_count:i:r|designator_x:l:r|designator_y:l:r'
        + '|unique_id:s:r|lib_ref:s:r|comment:s:r';
End;

Function RowsPrjPartSpec(Dummy : Integer) : String;
Begin
    Result := AmxSpec(0);
End;

{ Where the place starts in an id: the position of its LAST @, 0 for none. }
Function AmxAt(Id : String) : Integer;
Var
    I : Integer;
Begin
    Result := 0;
    For I := Length(Id) DownTo 1 Do
        If Copy(Id, I, 1) = '@' Then
        Begin
            Result := I;
            Exit;
        End;
End;

{ The sheet path of an id, '' when it has no @. }
Function AmxIdSheet(Id : String) : String;
Var
    P : Integer;
Begin
    Result := '';
    P := AmxAt(Id);
    If P > 1 Then Result := Copy(Id, 1, P - 1);
End;

{ Whether an id is path@x,y with x and y canonical integers. }
Function AmxIdOk(Id : String) : Boolean;
Var
    P, C : Integer;
    Place : String;
Begin
    Result := False;
    P := AmxAt(Id);
    If P <= 1 Then Exit;
    Place := Copy(Id, P + 1, Length(Id));
    C := Pos(',', Place);
    If C <= 1 Then Exit;
    Result := RowsIntStr(Copy(Place, 1, C - 1)) And RowsIntStr(Copy(Place, C + 1, Length(Place)));
End;

{ The part's own id out of a compiled-model unique id ('$$$\' + the id). }
Function AmxUid(Text : String) : String;
Var
    I : Integer;
Begin
    Result := Text;
    For I := Length(Text) DownTo 1 Do
        If Copy(Text, I, 1) = '\' Then
        Begin
            Result := Copy(Text, I + 1, Length(Text));
            Exit;
        End;
End;

{ The project a call works on: project_path (or document_path), else the  }
{ focused project. Nil when there is none.                                 }
Function AmxProjectOf(Params : String; Var Path : String) : IProject;
Var
    Workspace : IWorkspace;
Begin
    Result := Nil;
    Path := Trim(ExtractJsonValue(Params, 'project_path'));
    If Path = '' Then Path := Trim(ExtractJsonValue(Params, 'document_path'));
    Workspace := GetWorkspace;
    If Workspace = Nil Then Exit;
    If Path <> '' Then
        Result := FindProjectByPath(Workspace, Path)
    Else
        Result := Workspace.DM_FocusedProject;
    If Result <> Nil Then
    Begin
        Try Path := Result.DM_ProjectFullPath; Except End;
    End;
End;

{ One field of a compiled-model part. PartV is the IPart (or, for a part  }
{ with no sub-parts, the IComponent), Comp its component.                 }
Function AmxDmGet(PartV : Variant; Comp : IComponent; Field : String; Id : String;
    Sheet : String) : String;
Begin
    Result := '';
    Try
        If Field = 'id' Then Result := Id
        Else If Field = 'sheet' Then Result := Sheet
        Else If Field = 'x' Then Result := IntToStr(PartV.DM_LocationX)
        Else If Field = 'y' Then Result := IntToStr(PartV.DM_LocationY)
        Else If Field = 'designator' Then Result := PartV.DM_LogicalDesignator
        Else If Field = 'locked' Then Result := BoolToJsonStr(PartV.DM_DesignatorLocked)
        Else If Field = 'part' Then Result := IntToStr(PartV.DM_PartID)
        Else If Field = 'part_locked' Then Result := BoolToJsonStr(PartV.DM_PartIdLocked)
        Else If Field = 'part_count' Then Result := IntToStr(Comp.DM_MaxPartCount)
        Else If Field = 'designator_x' Then Result := IntToStr(PartV.DM_DesignatorLocationX)
        Else If Field = 'designator_y' Then Result := IntToStr(PartV.DM_DesignatorLocationY)
        Else If Field = 'unique_id' Then Result := AmxUid(PartV.DM_UniqueId)
        Else If Field = 'lib_ref' Then Result := PartV.DM_LibraryReference
        Else If Field = 'comment' Then Result := Comp.DM_Comment;
    Except
        Result := '';
    End;
End;

{ One field of a placed part on its sheet (the writer's guards and read-back). }
Function AmxSchGet(Comp : ISch_Component; Field : String; Id : String;
    Sheet : String) : String;
Begin
    Result := '';
    Try
        If Field = 'id' Then Result := Id
        Else If Field = 'sheet' Then Result := Sheet
        Else If Field = 'x' Then Result := IntToStr(Comp.Location.X)
        Else If Field = 'y' Then Result := IntToStr(Comp.Location.Y)
        Else If Field = 'designator' Then Result := Comp.Designator.Text
        Else If Field = 'locked' Then Result := BoolToJsonStr(Comp.DesignatorLocked)
        Else If Field = 'part' Then Result := IntToStr(Comp.CurrentPartID)
        Else If Field = 'part_locked' Then Result := BoolToJsonStr(Comp.PartIdLocked)
        Else If Field = 'part_count' Then Result := IntToStr(Comp.PartCount)
        Else If Field = 'designator_x' Then Result := IntToStr(Comp.Designator.Location.X)
        Else If Field = 'designator_y' Then Result := IntToStr(Comp.Designator.Location.Y)
        Else If Field = 'unique_id' Then Result := Trim(Comp.UniqueId)
        Else If Field = 'lib_ref' Then Result := Comp.LibReference
        Else If Field = 'comment' Then Result := Comp.Comment.Text;
    Except
        Result := '';
    End;
End;

{ Write one field of a placed part (inside the caller's modify bracket). }
Function AmxSchSet(Comp : ISch_Component; Field : String; Value : String) : Boolean;
Var
    N : Integer;
Begin
    Result := False;
    Try
        If Field = 'designator' Then
        Begin
            Comp.Designator.Text := Value;
            Result := True;
        End
        Else If Field = 'locked' Then
        Begin
            Comp.DesignatorLocked := LowerCase(Value) = 'true';
            Result := True;
        End
        Else If Field = 'part_locked' Then
        Begin
            Comp.PartIdLocked := LowerCase(Value) = 'true';
            Result := True;
        End
        Else If Field = 'part' Then
        Begin
            N := RowsIntOf(Value);
            { Two spellings of one write (as SetSchPartId); the read-back decides. }
            Try Comp.SetState_CurrentPartID(N); Except { read back by the writer } End;
            Try Comp.CurrentPartID := N; Except { read back by the writer } End;
            Result := True;
        End;
    Except
        Result := False;
    End;
End;

{ Whether a value read is the one a guard (Exact false: text ignoring case) }
{ or a write (Exact true: text exactly) asked for.                          }
Function AmxSame(FieldType : String; Have : String; Want : String; Exact : Boolean) : Boolean;
Begin
    If Exact And (FieldType = 's') Then
        Result := Have = Trim(Want)
    Else
        Result := RowsCondHolds(FieldType, Have, '=', Trim(Want));
End;

{ Whether a sheet is in the read's scope: no pattern, or the pattern       }
{ (wildcards * ?) matches its file name or its full path.                  }
Function AmxSheetWanted(Path : String; Pattern : String) : Boolean;
Begin
    Result := True;
    If Pattern = '' Then Exit;
    Result := RowsCondHolds('s', ExtractFileName(Path), '~', Pattern)
        Or RowsCondHolds('s', Path, '~', Pattern);
End;

{ Whether fields S .. E - 1 of a row write Name. }
Function AmxRowWrites(Keys : TStringList; S : Integer; E : Integer; Name : String) : Boolean;
Var
    F : Integer;
Begin
    Result := False;
    For F := S To E - 1 Do
        If Keys.Strings[F] = Name Then
        Begin
            Result := True;
            Exit;
        End;
End;

{ A schematic sheet by path, loaded without a tab when it is not; Nil for  }
{ none, or a library.                                                      }
Function AmxSheetDoc(Path : String) : ISch_Document;
Var
    Doc : ISch_Document;
    IsLib : Boolean;
Begin
    Result := Nil;
    Doc := SchDocByPathLoading(Path);
    If Doc = Nil Then Exit;
    IsLib := False;
    Try IsLib := (Doc.ObjectId = eSchLib); Except IsLib := False; End;
    If Not IsLib Then Result := Doc;
End;

{..............................................................................}
{ rows.read_rows doc=project kind=part / annotation_matrix.get_state          }
{ An OPEN sheet is read from the sheet itself (its placed parts, first level): }
{ MEASURED (AD 26.12, 2026-12-01) the compiled model kept the parts of an open }
{ sheet as they were at an earlier compile: parts placed by script were       }
{ missing after DM_Compile, and a sheet written and saved still read its old  }
{ designator. A sheet that is NOT open is read from the compiled model, which }
{ for it is the file: no sheet is loaded. Scope: sheet = a file name or full  }
{ path, wildcards * ?; compile=false skips the compile (the closed sheets are }
{ then read as last compiled). document_path or project_path = an open        }
{ .PrjPcb, default the focused project.                                       }
{..............................................................................}

{ One field of a row, from the sheet (OnSheet) or the compiled model. }
Function AmxGet(OnSheet : Boolean; Comp : ISch_Component; PartV : Variant;
    DmComp : IComponent; Field : String; Id : String; Sheet : String) : String;
Begin
    If OnSheet Then
        Result := AmxSchGet(Comp, Field, Id, Sheet)
    Else
        Result := AmxDmGet(PartV, DmComp, Field, Id, Sheet);
End;

{ Whether a row meets every condition of the where. }
Function AmxKeep(OnSheet : Boolean; Comp : ISch_Component; PartV : Variant;
    DmComp : IComponent; Id : String; Sheet : String; Conds : TStringList;
    CF : TStringList; CO : TStringList; CV : TStringList; CT : TStringList) : Boolean;
Var
    C : Integer;
Begin
    Result := True;
    C := 0;
    While Result And (C < Conds.Count) Do
    Begin
        Result := RowsCondHolds(RowsCol(CT, C),
            AmxGet(OnSheet, Comp, PartV, DmComp, RowsCol(CF, C), Id, Sheet),
            RowsCol(CO, C), RowsCol(CV, C));
        Inc(C);
    End;
End;

{ The reply row of a part: its fields in the order asked. }
Function AmxLine(OnSheet : Boolean; Comp : ISch_Component; PartV : Variant;
    DmComp : IComponent; Id : String; Sheet : String; Fields : TStringList;
    Types : TStringList; CellCache : TStringList) : String;
Var
    FI : Integer;
Begin
    Result := '';
    For FI := 0 To Fields.Count - 1 Do
    Begin
        If Result <> '' Then Result := Result + ',';
        Result := Result + RowsCellCached(Types.Strings[FI],
            AmxGet(OnSheet, Comp, PartV, DmComp, Fields.Strings[FI], Id, Sheet), FI, CellCache);
    End;
    Result := '[' + Result + ']';
End;

Function AmxRead(Params : String; RequestId : String; DefaultLimit : Integer) : String;
Var
    CellCache, Fields, Types, Conds, Lines, CF, CO, CV, CT : TStringList;
    Spec, Units, Problem, PrjPath, Pattern, Sheet, Kind, Id, Xs, Ys : String;
    Note : String;
    Project : IProject;
    Doc : IDocument;
    DmComp : IComponent;
    DmPart : IPart;
    PartV : Variant;
    SheetDoc : ISch_Document;
    Iter : ISch_Iterator;
    Gfx : ISch_GraphicalObject;
    Comp : ISch_Component;
    Offset, Limit, Matched, Scanned, I, J, K, N, CompN, SubN, FromSheet, FromModel : Integer;
    More, Stop, Compiled, HavePart, IsLib : Boolean;
Begin
    Units := ExtractJsonValue(Params, 'units');
    If UnitsProblem(Units) <> '' Then
    Begin
        Result := BuildErrorResponse(RequestId, 'BAD_UNITS', UnitsProblem(Units));
        Exit;
    End;
    Units := 'coord';    { numbers are scaled integers (RowsCore) }
    Spec := AmxSpec(0);
    Pattern := Trim(ExtractJsonValue(Params, 'sheet'));
    Offset := RowsIntOr(ExtractJsonValue(Params, 'offset'), 0);
    If Offset < 0 Then Offset := 0;
    Limit := RowsIntOr(ExtractJsonValue(Params, 'limit'), DefaultLimit);
    If Limit < 0 Then Limit := 0;

    Fields := RowsParseFields(Spec, ExtractJsonValue(Params, 'fields'), Problem);
    Types := RowsFieldTypes(Spec, Fields);
    CellCache := RowsCellCache(Fields.Count);
    Conds := Nil;
    CF := Nil;  CO := Nil;  CV := Nil;  CT := Nil;
    Lines := TStringList.Create;
    Try
        If Problem <> '' Then
        Begin
            Result := BuildErrorResponse(RequestId, 'BAD_FIELD', Problem);
            Exit;
        End;
        Conds := RowsCompileWhere(Spec, ExtractJsonValue(Params, 'where'), Problem);
        If Problem <> '' Then
        Begin
            Result := BuildErrorResponse(RequestId, 'BAD_WHERE', Problem);
            Exit;
        End;
        CF := RowsColumn(Conds, 0);
        CO := RowsColumn(Conds, 1);
        CV := RowsColumn(Conds, 2);
        CT := RowsColumn(Conds, 3);
        Project := AmxProjectOf(Params, PrjPath);
        If Project = Nil Then
        Begin
            Result := BuildErrorResponse(RequestId, 'NO_PROJECT',
                'No project is focused and project_path did not name an open one');
            Exit;
        End;
        Compiled := LowerCase(Trim(ExtractJsonValue(Params, 'compile'))) <> 'false';
        If Compiled Then
        Begin
            { A compile would rebuild and install a library package. }
            If IsLibraryPackage(Project) Then Compiled := False
            Else
            Begin
                Try Project.DM_Compile; Except Compiled := False; End;
            End;
        End;
        RowsProfMark('compile');

        Matched := 0;
        Scanned := 0;
        FromSheet := 0;
        FromModel := 0;
        More := False;
        Stop := False;
        N := Project.DM_LogicalDocumentCount;
        I := 0;
        While (I < N) And (Not Stop) Do
        Begin
            Doc := Nil;
            Try Doc := Project.DM_LogicalDocuments(I); Except Doc := Nil; End;
            Inc(I);
            If Doc = Nil Then Continue;
            Kind := '';
            Try Kind := Doc.DM_DocumentKind; Except Kind := ''; End;
            If UpperCase(Kind) <> 'SCH' Then Continue;
            Sheet := Doc.DM_FullPath;
            If Not AmxSheetWanted(Sheet, Pattern) Then Continue;
            { Open (never loaded here): read the sheet itself. The lookup is   }
            { the counted one every project loop uses (ProjectSheet). A sheet  }
            { that is not open is NOT skipped: it is read from the compiled    }
            { model below, so it comes off the skipped count again.            }
            SheetDoc := ProjectSheet(Sheet);
            If SheetDoc = Nil Then SheetReadAnotherWay(0);
            If SheetDoc <> Nil Then
            Begin
                IsLib := False;
                Try IsLib := (SheetDoc.ObjectId = eSchLib); Except IsLib := False; End;
                If IsLib Then SheetDoc := Nil;
            End;
            If SheetDoc <> Nil Then
            Begin
                Inc(FromSheet);
                Iter := SheetDoc.SchIterator_Create;
                Try
                    Iter.SetState_IterationDepth(eIterateFirstLevel);
                    Iter.AddFilter_ObjectSet(MkSet(eSchComponent));
                    Gfx := Iter.FirstSchObject;
                    While (Gfx <> Nil) And (Not Stop) Do
                    Begin
                        Comp := Gfx;
                        Gfx := Iter.NextSchObject;
                        Id := Sheet + '@' + AmxSchGet(Comp, 'x', '', Sheet) + ','
                            + AmxSchGet(Comp, 'y', '', Sheet);
                        Inc(Scanned);
                        If Not AmxKeep(True, Comp, PartV, Nil, Id, Sheet, Conds, CF, CO, CV, CT) Then
                            Continue;
                        Inc(Matched);
                        If Matched <= Offset Then Continue;
                        If (Limit > 0) And (Lines.Count >= Limit) Then
                        Begin
                            More := True;
                            Stop := True;
                            Continue;
                        End;
                        Lines.Add(AmxLine(True, Comp, PartV, Nil, Id, Sheet, Fields, Types, CellCache));
                    End;
                Finally
                    SheetDoc.SchIterator_Destroy(Iter);
                End;
                Continue;
            End;
            { Not open: the compiled model, which for it is the file. }
            Inc(FromModel);
            CompN := 0;
            Try CompN := Doc.DM_ComponentCount; Except CompN := 0; End;
            J := 0;
            While (J < CompN) And (Not Stop) Do
            Begin
                DmComp := Nil;
                Try DmComp := Doc.DM_Components(J); Except DmComp := Nil; End;
                Inc(J);
                If DmComp = Nil Then Continue;
                SubN := 0;
                Try SubN := DmComp.DM_SubPartCount; Except SubN := 0; End;
                { A component with no sub-parts is its own (one) part. }
                K := 0;
                While (K < SubN) Or ((K = 0) And (SubN < 1)) Do
                Begin
                    If Stop Then Break;
                    HavePart := True;
                    If SubN < 1 Then
                        PartV := DmComp
                    Else
                    Begin
                        DmPart := Nil;
                        Try DmPart := DmComp.DM_SubParts(K); Except DmPart := Nil; End;
                        If DmPart = Nil Then HavePart := False Else PartV := DmPart;
                    End;
                    Inc(K);
                    If Not HavePart Then Continue;
                    Xs := AmxDmGet(PartV, DmComp, 'x', '', Sheet);
                    Ys := AmxDmGet(PartV, DmComp, 'y', '', Sheet);
                    If (Xs = '') Or (Ys = '') Then Continue;
                    Id := Sheet + '@' + Xs + ',' + Ys;
                    Inc(Scanned);
                    If Not AmxKeep(False, Nil, PartV, DmComp, Id, Sheet, Conds, CF, CO, CV, CT) Then
                        Continue;
                    Inc(Matched);
                    If Matched <= Offset Then Continue;
                    If (Limit > 0) And (Lines.Count >= Limit) Then
                    Begin
                        More := True;
                        Stop := True;
                        Continue;
                    End;
                    Lines.Add(AmxLine(False, Nil, PartV, DmComp, Id, Sheet, Fields, Types, CellCache));
                End;
            End;
        End;

        If Compiled Then Note := 'compiled' Else Note := 'not compiled (compile=false)';
        Result := RowsReadReply('project', 'part', Units, Fields, Lines, Offset, More,
            Scanned, Note);
        Result := Copy(Result, 1, Length(Result) - 1)
            + ',"project":"' + EscapeJsonString(PrjPath) + '"'
            + ',"sheets_open":' + IntToStr(FromSheet)
            + ',"sheets_from_model":' + IntToStr(FromModel)
            + ',"compiled":' + BoolToJsonStr(Compiled) + '}';
        Result := BuildSuccessResponse(RequestId, Result);
    Finally
        CellCache.Free;
        Fields.Free;
        Types.Free;
        If Conds <> Nil Then Conds.Free;
        If CF <> Nil Then CF.Free;
        If CO <> Nil Then CO.Free;
        If CV <> Nil Then CV.Free;
        If CT <> Nil Then CT.Free;
        Lines.Free;
    End;
End;

{..............................................................................}
{ rows.write_rows doc=project kind=part / annotation_matrix.set_state         }
{ Writable: designator, locked, part, part_locked. Every row is checked       }
{ first (its part found, alone at its place, guards and locks); one refusal  }
{ writes nothing. ignore_locks=true lets a row change a locked designator or  }
{ part id without writing the lock.                                          }
{..............................................................................}

Function AmxWrite(Params : String; RequestId : String) : String;
Var
    RS, RE, FKeys, FVals, FTypes, Ids, Texts, Hits, Was, SheetPaths, Changed : TStringList;
    Results : TStringList;
    Spec, Problem, Code, Sheet, Id, Key, Value, Have, Notes, Rec, WasRec : String;
    SheetDoc : ISch_Document;
    Iter : ISch_Iterator;
    Gfx : ISch_GraphicalObject;
    Comp : ISch_Component;
    K, S, E, F, P, Pass, Written, Unchanged, Failed, Wrote, W : Integer;
    Ok, Same, IgnoreLocks : Boolean;
Begin
    Spec := AmxSpec(0);
    IgnoreLocks := LowerCase(Trim(ExtractJsonValue(Params, 'ignore_locks'))) = 'true';
    RS := TStringList.Create;
    RE := TStringList.Create;
    FKeys := TStringList.Create;
    FVals := TStringList.Create;
    FTypes := TStringList.Create;
    Ids := TStringList.Create;
    Texts := TStringList.Create;
    Hits := TStringList.Create;
    Was := TStringList.Create;
    SheetPaths := TStringList.Create;
    Changed := TStringList.Create;
    Results := TStringList.Create;
    Try
        Problem := RowsTakeRows(Spec, Params, '', Ids, Texts, RS, RE, FKeys, FVals,
            FTypes, Code);
        If Problem <> '' Then
        Begin
            Result := BuildErrorResponse(RequestId, Code, Problem);
            Exit;
        End;
        Notes := '';
        For K := 0 To Ids.Count - 1 Do
        Begin
            Hits.Add('0');
            Was.Add('-');    { a dash, then the values before the write }
            Id := Ids.Strings[K];
            If Not AmxIdOk(Id) Then
                Notes := Notes + 'row ' + Id + ': an id is the sheet path, @ and the '
                    + 'place x,y as a read gives it;'
            Else
            Begin
                Sheet := AmxIdSheet(Id);
                If SheetPaths.IndexOf(Sheet) < 0 Then SheetPaths.Add(Sheet);
            End;
        End;
        If Notes <> '' Then
        Begin
            Result := BuildErrorResponse(RequestId, 'BAD_ROWS', Notes + ' nothing was changed');
            Exit;
        End;
        { Every sheet the rows name, loaded (no tab) when it is not. }
        For P := 0 To SheetPaths.Count - 1 Do
            If AmxSheetDoc(SheetPaths.Strings[P]) = Nil Then
                Notes := Notes + 'no schematic sheet ' + SheetPaths.Strings[P] + ';';
        If Notes <> '' Then
        Begin
            Result := BuildErrorResponse(RequestId, 'ROWS_REFUSED', Notes
                + ' nothing was changed');
            Exit;
        End;
        RowsProfMark('open');

        Written := 0;
        Unchanged := 0;
        Failed := 0;
        For Pass := 1 To 2 Do
        Begin
            For P := 0 To SheetPaths.Count - 1 Do
            Begin
                Sheet := SheetPaths.Strings[P];
                SheetDoc := AmxSheetDoc(Sheet);
                If SheetDoc = Nil Then Continue;
                Wrote := 0;
                If Pass = 2 Then SchBeginEdit(SheetDoc, '');
                Iter := SheetDoc.SchIterator_Create;
                Try
                    Iter.SetState_IterationDepth(eIterateFirstLevel);
                    Iter.AddFilter_ObjectSet(MkSet(eSchComponent));
                    Gfx := Iter.FirstSchObject;
                    While Gfx <> Nil Do
                    Begin
                        Comp := Gfx;
                        Id := Sheet + '@' + AmxSchGet(Comp, 'x', '', Sheet) + ','
                            + AmxSchGet(Comp, 'y', '', Sheet);
                        K := Ids.IndexOf(Id);
                        If (K >= 0) And (Pass = 1) Then
                        Begin
                            Hits.Strings[K] := IntToStr(StrToInt(Hits.Strings[K]) + 1);
                            S := StrToInt(RS.Strings[K]);
                            E := StrToInt(RE.Strings[K]);
                            WasRec := '';
                            For F := S To E - 1 Do
                            Begin
                                Key := FKeys.Strings[F];
                                If Key = 'id' Then Continue;
                                Value := FVals.Strings[F];
                                If Copy(Key, 1, 1) = '?' Then
                                Begin
                                    Key := Copy(Key, 2, Length(Key));
                                    Have := AmxSchGet(Comp, Key, Id, Sheet);
                                    If Not AmxSame(FTypes.Strings[F], Have, Value, False) Then
                                        Notes := Notes + 'row ' + Id + ': ' + Key + ' is '
                                            + Have + ', not ' + Value + ';';
                                    Continue;
                                End;
                                Have := AmxSchGet(Comp, Key, Id, Sheet);
                                If WasRec <> '' Then WasRec := WasRec + ',';
                                WasRec := WasRec + '"' + Key + '":' + RowsCell(FTypes.Strings[F], Have);
                            End;
                            Was.Strings[K] := '-' + WasRec;
                            If Not IgnoreLocks Then
                            Begin
                                If AmxRowWrites(FKeys, S, E, 'designator')
                                    And (Not AmxRowWrites(FKeys, S, E, 'locked'))
                                    And (AmxSchGet(Comp, 'locked', Id, Sheet) = 'true')
                                    And (Not AmxSame('s', AmxSchGet(Comp, 'designator', Id, Sheet),
                                        RowsFlatValue(FKeys, FVals, S, E, 'designator'), True)) Then
                                    Notes := Notes + 'row ' + Id + ': the designator '
                                        + AmxSchGet(Comp, 'designator', Id, Sheet)
                                        + ' is locked (write locked in the same row, or ignore_locks);';
                                If AmxRowWrites(FKeys, S, E, 'part')
                                    And (Not AmxRowWrites(FKeys, S, E, 'part_locked'))
                                    And (AmxSchGet(Comp, 'part_locked', Id, Sheet) = 'true')
                                    And (AmxSchGet(Comp, 'part', Id, Sheet)
                                        <> RowsFlatValue(FKeys, FVals, S, E, 'part')) Then
                                    Notes := Notes + 'row ' + Id + ': the part id is locked '
                                        + '(write part_locked in the same row, or ignore_locks);';
                            End;
                        End
                        Else If (K >= 0) And (Pass = 2) Then
                        Begin
                            S := StrToInt(RS.Strings[K]);
                            E := StrToInt(RE.Strings[K]);
                            Same := True;
                            For F := S To E - 1 Do
                            Begin
                                Key := FKeys.Strings[F];
                                If (Key = 'id') Or (Copy(Key, 1, 1) = '?') Then Continue;
                                If Not AmxSame(FTypes.Strings[F], AmxSchGet(Comp, Key, Id, Sheet),
                                    FVals.Strings[F], True) Then Same := False;
                            End;
                            Ok := True;
                            If Same Then
                                Inc(Unchanged)
                            Else
                            Begin
                                SchBeginModify(Comp);
                                { The part shown first, then its name, then the locks }
                                { (a row may lock what it just wrote).                }
                                For W := 0 To 3 Do
                                Begin
                                    Case W Of
                                        0: Key := 'part';
                                        1: Key := 'designator';
                                        2: Key := 'part_locked';
                                    Else
                                        Key := 'locked';
                                    End;
                                    If Not AmxRowWrites(FKeys, S, E, Key) Then Continue;
                                    If Not AmxSchSet(Comp, Key,
                                        RowsFlatValue(FKeys, FVals, S, E, Key)) Then
                                    Begin
                                        Ok := False;
                                        Notes := Notes + 'row ' + Id + ': ' + Key
                                            + ' was not written;';
                                    End;
                                End;
                                SchEndModify(Comp);
                                RefreshSchObjectRender(Comp);
                                Inc(Written);
                                Inc(Wrote);
                            End;
                            { Every written field read back. }
                            Rec := '';
                            For F := S To E - 1 Do
                            Begin
                                Key := FKeys.Strings[F];
                                If (Key = 'id') Or (Copy(Key, 1, 1) = '?') Then Continue;
                                Value := FVals.Strings[F];
                                Have := AmxSchGet(Comp, Key, Id, Sheet);
                                If Not AmxSame(FTypes.Strings[F], Have, Value, True) Then
                                Begin
                                    Ok := False;
                                    Notes := Notes + 'row ' + Id + ': ' + Key + ' reads '
                                        + Have + ' after writing ' + Value + ';';
                                End;
                                Rec := Rec + ',"' + Key + '":' + RowsCell(FTypes.Strings[F], Have);
                            End;
                            If Not Ok Then Inc(Failed);
                            Results.Add('{"id":"' + EscapeJsonString(Id) + '","ok":'
                                + BoolToJsonStr(Ok) + ',"unchanged":' + BoolToJsonStr(Same)
                                + Rec + ',"was":{' + Copy(Was.Strings[K], 2, Length(Was.Strings[K])) + '}}');
                        End;
                        Gfx := Iter.NextSchObject;
                    End;
                Finally
                    SheetDoc.SchIterator_Destroy(Iter);
                    If Pass = 2 Then SchEndEdit(SheetDoc, 'Edit');
                End;
                If (Pass = 2) And (Wrote > 0) Then
                Begin
                    Try SheetDoc.GraphicallyInvalidate; Except End;
                    MarkDocDirtyByPath(SchDocPath(SheetDoc));
                    Changed.Add('"' + EscapeJsonString(Sheet) + '"');
                End;
            End;
            If Pass = 1 Then
            Begin
                For K := 0 To Ids.Count - 1 Do
                Begin
                    If Hits.Strings[K] = '0' Then
                        Notes := Notes + 'row ' + Ids.Strings[K] + ': no part at that place '
                            + '(moved, added or removed since the read?);'
                    Else If Hits.Strings[K] <> '1' Then
                        Notes := Notes + 'row ' + Ids.Strings[K] + ': ' + Hits.Strings[K]
                            + ' parts at that place;';
                End;
                If Notes <> '' Then
                Begin
                    Result := BuildErrorResponse(RequestId, 'ROWS_REFUSED',
                        Notes + ' nothing was changed; read the parts again');
                    Exit;
                End;
                RowsProfMark('find');
            End;
        End;

        Result := RowsWriteReplySkip('project', 'part', Ids.Count, Written, Unchanged, Failed,
            0, Results, Notes);
        Result := Copy(Result, 1, Length(Result) - 1)
            + ',"sheets":[' + RowsJoin(Changed) + ']}';
        Result := BuildSuccessResponse(RequestId, Result);
    Finally
        RS.Free;  RE.Free;  FKeys.Free;  FVals.Free;  FTypes.Free;
        Ids.Free;  Texts.Free;  Hits.Free;  Was.Free;  SheetPaths.Free;  Changed.Free;
        Results.Free;
    End;
End;

{..............................................................................}
{ annotation_matrix.get_settings - what Altium's Annotate dialog keeps, read  }
{ only: per sheet its DM_AnnotationOptions, per project DM_GetAnnotationOptions.}
{ Both option interfaces are missing from the script engine's type table: they }
{ are held in Variants (their members work). The matching parameters' NAMES   }
{ do not come back (GetMatchParam leaves its out parameters empty), only how  }
{ many there are. Altium's own numbers are given as they are.                }
{..............................................................................}

Function AmxSettings(Params : String; RequestId : String) : String;
Var
    Project : IProject;
    Doc : IDocument;
    Opt, Annot : Variant;
    PrjPath, Kind, Sheet, Rec, Body : String;
    Lines : TStringList;
    I, N : Integer;
Begin
    Project := AmxProjectOf(Params, PrjPath);
    If Project = Nil Then
    Begin
        Result := BuildErrorResponse(RequestId, 'NO_PROJECT',
            'No project is focused and project_path did not name an open one');
        Exit;
    End;
    Lines := TStringList.Create;
    Try
        N := Project.DM_LogicalDocumentCount;
        For I := 0 To N - 1 Do
        Begin
            Doc := Nil;
            Try Doc := Project.DM_LogicalDocuments(I); Except Doc := Nil; End;
            If Doc = Nil Then Continue;
            Kind := '';
            Try Kind := Doc.DM_DocumentKind; Except Kind := ''; End;
            If UpperCase(Kind) <> 'SCH' Then Continue;
            Sheet := Doc.DM_FullPath;
            Rec := '{"sheet":"' + EscapeJsonString(Sheet) + '"';
            Try
                Opt := Doc.DM_AnnotationOptions;
                Rec := Rec + ',"enabled":' + BoolToJsonStr(Opt.AnnotationEnabled)
                    + ',"scope":' + IntToStr(Opt.AnnotationScope)
                    + ',"order":' + IntToStr(Opt.AnnotationOrder)
                    + ',"index_control":' + BoolToJsonStr(Opt.AnnotationIndexControlEnabled)
                    + ',"start":' + IntToStr(Opt.AnnotationStartValue)
                    + ',"suffix":"' + EscapeJsonString(Opt.AnnotationSuffix) + '"';
            Except
                Rec := Rec + ',"error":"the sheet options could not be read"';
            End;
            Lines.Add(Rec + '}');
        End;
        Body := '{"project":"' + EscapeJsonString(PrjPath) + '"'
            + ',"sheets":[' + RowsJoin(Lines) + ']';
        Try
            Annot := Project.DM_GetAnnotationOptions;
            Body := Body + ',"options":{"sort_order":' + IntToStr(Annot.GetSortOrder)
                + ',"process_location":' + IntToStr(Annot.GetSortLocation)
                + ',"complete_packages":' + IntToStr(Annot.GetPackageCompletion)
                + ',"replace_subparts":' + IntToStr(Annot.GetReplaceSubparts)
                + ',"match_parameter_count":' + IntToStr(Annot.GetMatchParamsCount) + '}';
        Except
            Body := Body + ',"options":null';
        End;
        Result := BuildSuccessResponse(RequestId, Body + '}');
    Finally
        Lines.Free;
    End;
End;

{ The rows kind project/part (Rows.pas routes to these). }
Function RowsPrjPartRead(Params : String; RequestId : String) : String;
Begin
    Result := AmxRead(Params, RequestId, 5000);
End;

Function RowsPrjPartWrite(Params : String; RequestId : String) : String;
Begin
    Result := AmxWrite(Params, RequestId);
End;

{ annotation_matrix.get_settings / get_state / set_state. get_state has no  }
{ row limit unless one is asked for.                                        }
Function HandleAnnotationMatrixCommand(Action : String; Params : String;
    RequestId : String) : String;
Begin
    RowsProfStart(Params);
    If Action = 'get_settings' Then
        Result := AmxSettings(Params, RequestId)
    Else If Action = 'get_state' Then
        Result := AmxRead(Params, RequestId, 0)
    Else If Action = 'set_state' Then
        Result := AmxWrite(Params, RequestId)
    Else
        Result := BuildErrorResponse(RequestId, 'UNKNOWN_ACTION',
            'Unknown annotation_matrix action: ' + Action
            + '. Use get_settings, get_state or set_state.');
End;

{ UnitStamp_AnnotationMatrix - which build of AnnotationMatrix.pas Altium   }
{ compiled; 'dev' here. install-scripts writes the hash of this file into   }
{ the deployed copy.                                                         }
Function UnitStamp_AnnotationMatrix(Dummy : Integer) : String;
Begin
    Result := 'dev';
End;
