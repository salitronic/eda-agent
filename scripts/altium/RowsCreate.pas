{ SPDX-License-Identifier: Apache-2.0                                   }
{ Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>       }
{ Copyright (c) 2026 Vincent Himpe <vincent.himpe@gmail.com>            }
{..............................................................................}
{ RowsCreate.pas - rows.create_rows and rows.delete_rows: the ONE rows unit   }
{ that adds and removes objects. Compiles after the kinds it handles         }
{ (RowsPadVia, RowsPcbLib, RowsSchLib) and before Rows.pas, which routes     }
{ to it.                                                                      }
{..............................................................................}
{ rows.create_rows doc=pcblib kind=pad|via|track                               }
{                                                                              }
{ One new object per row, in ONE footprint (every row carries the same         }
{ ?footprint). like=<id>: each is a copy of that object (same kind, same       }
{ footprint) with the row's fields written over it -- a row of a pad cluster    }
{ is then only x, y, name. like empty: each is a new default object, so the    }
{ row carries everything. A row's id is the caller's own label; the reply      }
{ pairs it with the new object's id. No modify messages (the objects are not   }
{ placed while written) and no read-back: read the rows afterwards when the    }
{ result matters. A via takes x and y here, a pad its layer, although a        }
{ write_rows does not.                                                         }
{ Measured (AD 26.12, 2026-11-30): 1000 copied pads                            }
{ 1.1 s against 20 s through the pad creator.                                  }
{..............................................................................}

{ The kind's table with the fields only a create may set marked writable. }
Function RowsCreateSpec(Kind : String) : String;
Begin
    Result := '';
    If Kind = 'pad' Then
        Result := StringReplace(RowsPcbLibPadSpec(0), '|layer:s:r', '|layer:s:w', -1)
    Else If Kind = 'via' Then
        Result := StringReplace(RowsPcbLibViaSpec(0), '|x:l:r|y:l:r', '|x:l:w|y:l:w', -1)
    Else If Kind = 'track' Then
        Result := RowsPcbLibTrackSpec(0)
    Else If Kind = 'arc' Then
        Result := RowsPcbLibArcSpec(0)
    Else If Kind = 'text' Then
        Result := RowsPcbLibTextSpec(0)
    Else If Kind = 'region' Then
        Result := RowsPcbLibRegionSpec(0);
End;

{ The object with that id among the footprint's objects of one kind, as an }
{ UNPLACED COPY (the reference a group iterator hands out dies with it).   }
Function RowsCreateCopyOf(Footprint : IPCB_LibComponent; ObjKind : Integer;
    LikeId : String) : IPCB_Primitive;
Var
    GrpIter : IPCB_GroupIterator;
    Prim : IPCB_Primitive;
    Addr : String;
Begin
    Result := Nil;
    GrpIter := Footprint.GroupIterator_Create;
    Try
        GrpIter.AddFilter_ObjectSet(MkSet(ObjKind));
        Prim := GrpIter.FirstPCBObject;
        While (Prim <> Nil) And (Result = Nil) Do
        Begin
            Addr := '';
            Try Addr := IntToStr(Prim.I_ObjectAddress); Except End;
            If Addr = LikeId Then Result := Prim.Replicate
            Else Prim := GrpIter.NextPCBObject;
        End;
    Finally
        Footprint.GroupIterator_Destroy(GrpIter);
    End;
End;

{ A wire integer for the fast path: the exact character check, then the   }
{ conversion. MEASURED (AD 26.12, 2026-11-30, 20000 rounds):                }
{ RowsIntStr 97 us, StrToInt 43 us, StrToIntDef 188 us -- the "quick"       }
{ StrToIntDef route tried first was the SLOWER one, so it is gone. Clean is }
{ kept in the signature for the callers; it is not read.                    }
Function RowsFastInt(V : String; Clean : Boolean; Var N : Integer) : Boolean;
Begin
    Result := RowsIntStr(V);
    If Result Then N := StrToInt(V) Else N := 0;
End;

Function RowsPcbLibCreate(Kind : String; Params : String; RequestId : String) : String;
Var
    Spec, Units, LibPath, UsedPath, Problem, Code, FpName, LikeId, Notes, Keep : String;
    Key, V, LastLayerS, GeomProblem : String;
    PcbLib : IPCB_Library;
    Footprint : IPCB_LibComponent;
    Master, PrimNew : IPCB_Primitive;
    PadNew : IPCB_Pad;
    ViaNew : IPCB_Via;
    TrackNew : IPCB_Track;
    ArcNew : IPCB_Arc;
    TxtNew : IPCB_Text;
    Ids, Texts, Results : TStringList;
    RS, RE, Keys, Vals, Types : TStringList;
    XOrg, YOrg, K, S, E, F, ObjKind, Created, Failed : Integer;
    W0, O1, O2, O3, O4, OName, OId, OFp, N1, N2, N3, N4 : Integer;
    NRows, Last, I, KindNo : Integer;
    Fast, PlainIds, Uniform, Eligible, Clean : Boolean;
    Row0, VT, CRLF, IdsJ : String;
    LibBoard : IPCB_Board;
    LastLayer : TLayer;
    Ok : Boolean;
Begin
    Units := 'coord';
    Spec := RowsCreateSpec(Kind);
    If Kind = 'pad' Then ObjKind := ePadObject
    Else If Kind = 'via' Then ObjKind := eViaObject
    Else If Kind = 'arc' Then ObjKind := eArcObject
    Else If Kind = 'text' Then ObjKind := eTextObject
    Else If Kind = 'region' Then ObjKind := eRegionObject
    Else ObjKind := eTrackObject;
    LikeId := Trim(ExtractJsonValue(Params, 'like'));

    Ids := TStringList.Create;
    Texts := TStringList.Create;
    Results := TStringList.Create;
    RS := TStringList.Create;
    RE := TStringList.Create;
    Keys := TStringList.Create;
    Vals := TStringList.Create;
    Types := TStringList.Create;
    Try
        Problem := RowsTakeRows(Spec, Params, 'footprint',
            Ids, Texts, RS, RE, Keys, Vals, Types, Code);
        If Problem <> '' Then
        Begin
            Result := BuildErrorResponse(RequestId, Code, Problem);
            Exit;
        End;
        { THE PLAN, once for the table. Uniform = every row has the first row's }
        { fields in the first row's order: the key list is then that row's keys }
        { repeated, which ONE native replace tells (a walk of the rows cost     }
        { 0.33 s a thousand). The columns are found on that first row. Eligible }
        { = every written field only places the object (a pad also its name     }
        { and rotation): what a pad cluster, a via field or a row of lines is.  }
        CRLF := Chr(13) + Chr(10);
        NRows := Ids.Count;
        W0 := StrToInt(RE.Strings[0]) - StrToInt(RS.Strings[0]);
        KindNo := 3;
        If Kind = 'pad' Then KindNo := 1
        Else If Kind = 'via' Then KindNo := 2
        Else If Kind = 'arc' Then KindNo := 4
        Else If Kind = 'text' Then KindNo := 5
        Else If Kind = 'region' Then KindNo := 6;
        O1 := -1;  O2 := -1;  O3 := -1;  O4 := -1;  OName := -1;  OId := -1;  OFp := -1;
        Uniform := (W0 > 0) And (Keys.Count = NRows * W0);
        Eligible := True;
        Row0 := '';
        If Uniform Then
            For F := 0 To W0 - 1 Do
            Begin
                Key := Keys.Strings[F];
                Row0 := Row0 + Key + CRLF;
                If Key = 'id' Then OId := F
                Else If Key = '?footprint' Then OFp := F
                Else If Copy(Key, 1, 1) = '?' Then Eligible := False
                Else If KindNo = 1 Then
                Begin
                    If Key = 'x' Then O1 := F
                    Else If Key = 'y' Then O2 := F
                    Else If Key = 'rotation' Then O3 := F
                    Else If Key = 'name' Then OName := F
                    Else Eligible := False;
                End
                Else If KindNo = 2 Then
                Begin
                    If Key = 'x' Then O1 := F
                    Else If Key = 'y' Then O2 := F
                    Else Eligible := False;
                End
                Else If KindNo = 3 Then
                Begin
                    If Key = 'x1' Then O1 := F
                    Else If Key = 'y1' Then O2 := F
                    Else If Key = 'x2' Then O3 := F
                    Else If Key = 'y2' Then O4 := F
                    Else Eligible := False;
                End
                { arcs and texts take the general writers }
                Else Eligible := False;
            End;
        If Uniform Then
            Uniform := (OId >= 0) And (StringReplace(Keys.Text, Row0, '', -1) = '');
        VT := CRLF + Vals.Text;
        Clean := (Pos('$', VT) = 0) And (Pos('+', VT) = 0) And (Pos('0x', VT) = 0)
            And (Pos('0X', VT) = 0) And (Pos('-x', VT) = 0) And (Pos('-X', VT) = 0)
            And (Pos(CRLF + 'x', VT) = 0) And (Pos(CRLF + 'X', VT) = 0)
            And (Pos(CRLF + ' ', VT) = 0);
        { labels with nothing to escape go into the reply as they are }
        PlainIds := (Pos('"', Ids.Text) = 0) And (Pos('\', Ids.Text) = 0);

        { one footprint a call, named by every row }
        FpName := '';
        If Uniform And (OFp >= 0) Then
        Begin
            FpName := Vals.Strings[OFp];
            I := 0;
            While (I < NRows) And (Vals.Strings[I * W0 + OFp] = FpName) Do Inc(I);
            If (I < NRows) Or (FpName = '') Then
            Begin
                If I >= NRows Then I := 0;
                Result := BuildErrorResponse(RequestId, 'BAD_ROWS',
                    'every row needs the same ?footprint= (row ' + Vals.Strings[I * W0 + OId]
                    + ' has "' + Vals.Strings[I * W0 + OFp] + '", the first "' + FpName
                    + '"); nothing was created');
                Exit;
            End;
        End
        Else
        For K := 0 To Ids.Count - 1 Do
        Begin
            V := RowsFlatValue(Keys, Vals, StrToInt(RS.Strings[K]),
                StrToInt(RE.Strings[K]), '?footprint');
            If K = 0 Then FpName := V;
            If (V = '') Or (V <> FpName) Then
            Begin
                Result := BuildErrorResponse(RequestId, 'BAD_ROWS',
                    'every row needs the same ?footprint= (row ' + Ids.Strings[K]
                    + ' has "' + V + '", the first "' + FpName + '"); nothing was created');
                Exit;
            End;
        End;
        RowsProfMark('plan');

        LibPath := ExtractJsonValue(Params, 'library_path');
        PcbLib := RowsOpenPcbLib(LibPath, UsedPath, Problem);
        If PcbLib = Nil Then
        Begin
            Result := BuildErrorResponse(RequestId, 'NO_PCBLIB', Problem);
            Exit;
        End;
        RowsProfMark('open');
        Footprint := PcbLibTarget(PcbLib, FpName, Problem);
        If Footprint = Nil Then
        Begin
            Result := BuildErrorResponse(RequestId, 'NO_FOOTPRINT',
                Problem + '; nothing was created');
            Exit;
        End;
        XOrg := 0;  YOrg := 0;
        Try XOrg := Footprint.X; Except End;
        Try YOrg := Footprint.Y; Except End;

        { The master every row is copied from: the object named, else a new }
        { default one. It is used itself for the last row.                  }
        Master := Nil;
        If LikeId <> '' Then
        Begin
            Master := RowsCreateCopyOf(Footprint, ObjKind, LikeId);
            If Master = Nil Then
            Begin
                Result := BuildErrorResponse(RequestId, 'ROWS_REFUSED',
                    'like=' + LikeId + ': no ' + Kind + ' with that id in ' + FpName
                    + '; nothing was created; read the ' + Kind + 's again');
                Exit;
            End;
        End
        Else
            Master := PCBServer.PCBObjectFactory(ObjKind, eNoDimension, eCreate_Default);
        RowsProfMark('find');

        { Every row checked against the document before the first object: a }
        { layer that resolves, a via whose hole fits its size. A fast table  }
        { carries neither a layer nor a size.                                }
        Fast := Uniform And Eligible And (LikeId <> '');
        Notes := '';
        LastLayerS := Chr(1);
        LastLayer := eNoLayer;
        If Not Fast Then
        For K := 0 To Ids.Count - 1 Do
        Begin
            S := StrToInt(RS.Strings[K]);
            E := StrToInt(RE.Strings[K]);
            V := RowsFlatValue(Keys, Vals, S, E, 'layer');
            If V <> '' Then
            Begin
                If V <> LastLayerS Then
                Begin
                    LastLayerS := V;
                    LastLayer := ResolveLayerId(PcbLib.Board, V);
                End;
                If LastLayer = eNoLayer Then
                    Notes := Notes + 'row ' + Ids.Strings[K] + ': no layer named "' + V + '";';
            End
            Else If (LikeId = '') And (Kind <> 'via') Then
                Notes := Notes + 'row ' + Ids.Strings[K] + ': a new ' + Kind + ' needs layer=;';
            If (Kind = 'region') And (LikeId = '') Then
            Begin
                V := RowsFlatValue(Keys, Vals, S, E, 'outline');
                If V = '' Then
                    Notes := Notes + 'row ' + Ids.Strings[K] + ': a new region needs outline=;'
                Else If Not RowsOutlineOk(V) Then
                    Notes := Notes + 'row ' + Ids.Strings[K] + ': outline is not three or more vertices x,y or x,y,sweep;';
            End;
            If Kind = 'via' Then
            Begin
                ViaNew := Master;
                GeomProblem := RowsPVViaGeomProblem(ViaNew,
                    RowsFlatValue(Keys, Vals, S, E, 'hole'),
                    RowsFlatValue(Keys, Vals, S, E, 'size'), Units);
                If GeomProblem <> '' Then
                    Notes := Notes + 'row ' + Ids.Strings[K] + ': ' + GeomProblem + ';';
            End;
        End;
        If Notes <> '' Then
        Begin
            Result := BuildErrorResponse(RequestId, 'ROWS_REFUSED',
                Notes + ' nothing was created');
            Exit;
        End;



        Created := 0;
        Failed := 0;
        LastLayerS := Chr(1);
        LastLayer := eNoLayer;
        PcbBeginEdit(0);
        Try
            If Fast Then
            Begin
                { THE FAST PATH: the rows in table order, row I at cell I * W0; }
                { a row costs its copy, its property writes and its filing.     }
                { The filing is written out here with the library's board in a }
                { local (AttachToCurrentFootprint asks the library for it twice  }
                { an object), and the reply takes the new ids as one list in the  }
                { order the rows came, not an object a row: a bare copy of a      }
                { pad is 0.8 ms and this loop took 1.5 with both.                 }
                Last := NRows - 1;
                LibBoard := PcbLib.Board;
                For I := 0 To Last Do
                Begin
                    S := I * W0;
                    Ok := True;
                    V := '';
                    Try
                        If I = Last Then PrimNew := Master
                        Else PrimNew := Master.Replicate;
                        If O1 >= 0 Then Ok := RowsFastInt(Vals.Strings[S + O1], Clean, N1);
                        If Ok And (O2 >= 0) Then Ok := RowsFastInt(Vals.Strings[S + O2], Clean, N2);
                        If Ok And (O3 >= 0) Then Ok := RowsFastInt(Vals.Strings[S + O3], Clean, N3);
                        If Ok And (O4 >= 0) Then Ok := RowsFastInt(Vals.Strings[S + O4], Clean, N4);
                        If Ok Then
                        Begin
                            If KindNo = 1 Then
                            Begin
                                PadNew := PrimNew;
                                If O3 >= 0 Then PadNew.Rotation := N3 / 10000.0;
                                If O1 >= 0 Then PadNew.X := XOrg + N1;
                                If O2 >= 0 Then PadNew.Y := YOrg + N2;
                                If OName >= 0 Then PadNew.Name := Vals.Strings[S + OName];
                            End
                            Else If KindNo = 2 Then
                            Begin
                                ViaNew := PrimNew;
                                If O1 >= 0 Then ViaNew.X := XOrg + N1;
                                If O2 >= 0 Then ViaNew.Y := YOrg + N2;
                            End
                            Else
                            Begin
                                TrackNew := PrimNew;
                                If O1 >= 0 Then TrackNew.X1 := XOrg + N1;
                                If O2 >= 0 Then TrackNew.Y1 := YOrg + N2;
                                If O3 >= 0 Then TrackNew.X2 := XOrg + N3;
                                If O4 >= 0 Then TrackNew.Y2 := YOrg + N4;
                            End;
                            { footprint and library board; only the board is told }
                            Footprint.AddPCBObject(PrimNew);
                            LibBoard.AddPCBObject(PrimNew);
                            PCBServer.SendMessageToRobots(LibBoard.I_ObjectAddress,
                                c_Broadcast, PCBM_BoardRegisteration, PrimNew.I_ObjectAddress);
                            V := IntToStr(PrimNew.I_ObjectAddress);
                        End;
                    Except
                        Ok := False;
                    End;
                    If Ok Then
                    Begin
                        Inc(Created);
                        Results.Add(V);
                    End
                    Else
                    Begin
                        Inc(Failed);
                        Notes := Notes + 'row ' + Vals.Strings[S + OId] + ': not created (a value is not a whole number, or Altium refused it);';
                        Results.Add('-');
                    End;
                End;
            End
            Else
            For K := 0 To Ids.Count - 1 Do
            Begin
                S := StrToInt(RS.Strings[K]);
                E := StrToInt(RE.Strings[K]);
                If K = Ids.Count - 1 Then PrimNew := Master
                Else PrimNew := Master.Replicate;
                Ok := PrimNew <> Nil;
                If Ok Then
                Begin
                    { the fields a write takes: not the label, not the guard }
                    Keep := '';
                    For F := S To E - 1 Do
                        If RowsFlatWrites(Keys, F) Then Keep := Keep + '1'
                        Else Keep := Keep + '0';
                    V := RowsFlatValue(Keys, Vals, S, E, 'layer');
                    If (V <> '') And (V <> LastLayerS) Then
                    Begin
                        LastLayerS := V;
                        LastLayer := ResolveLayerId(PcbLib.Board, V);
                    End;
                    Try
                        If Kind = 'pad' Then
                        Begin
                            PadNew := PrimNew;
                            If V <> '' Then PadNew.Layer := LastLayer;
                            Ok := RowsPVPadApply(PadNew, Keys, Vals, S, E, Keep, XOrg, YOrg,
                                True, Notes, False);
                        End
                        Else If Kind = 'via' Then
                        Begin
                            ViaNew := PrimNew;
                            Ok := RowsPVViaApply(ViaNew, Keys, Vals, S, E, Keep, Units,
                                Ids.Strings[K], Notes, False);
                            V := RowsFlatValue(Keys, Vals, S, E, 'x');
                            If V <> '' Then ViaNew.X := XOrg + RowsCoord(V, Units);
                            V := RowsFlatValue(Keys, Vals, S, E, 'y');
                            If V <> '' Then ViaNew.Y := YOrg + RowsCoord(V, Units);
                        End
                        Else If Kind = 'arc' Then
                        Begin
                            ArcNew := PrimNew;
                            For F := S To E - 1 Do
                                If RowsFlatWrites(Keys, F) Then
                                Begin
                                    Key := Keys.Strings[F];
                                    If Not RowsPcbLibArcSet(ArcNew, Key, Vals.Strings[F],
                                        XOrg, YOrg, Units, LastLayer) Then
                                    Begin
                                        Ok := False;
                                        Notes := Notes + 'row ' + Ids.Strings[K] + ': ' + Key
                                            + ' was not written;';
                                    End;
                                End;
                        End
                        Else If Kind = 'text' Then
                        Begin
                            TxtNew := PrimNew;
                            For F := S To E - 1 Do
                                If RowsFlatWrites(Keys, F) Then
                                Begin
                                    Key := Keys.Strings[F];
                                    If Not RowsPcbLibTextSet(TxtNew, Key, Vals.Strings[F],
                                        XOrg, YOrg, Units, LastLayer) Then
                                    Begin
                                        Ok := False;
                                        Notes := Notes + 'row ' + Ids.Strings[K] + ': ' + Key
                                            + ' was not written;';
                                    End;
                                End;
                        End
                        Else If Kind = 'region' Then
                        Begin
                            For F := S To E - 1 Do
                                If RowsFlatWrites(Keys, F) Then
                                Begin
                                    Key := Keys.Strings[F];
                                    If Not RowsPcbLibMoreSet(PrimNew, 'region', Key, Vals.Strings[F],
                                        XOrg, YOrg, Units, LastLayer) Then
                                    Begin
                                        Ok := False;
                                        Notes := Notes + 'row ' + Ids.Strings[K] + ': ' + Key
                                            + ' was not written;';
                                    End;
                                End;
                        End
                        Else
                        Begin
                            TrackNew := PrimNew;
                            For F := S To E - 1 Do
                                If RowsFlatWrites(Keys, F) Then
                                Begin
                                    Key := Keys.Strings[F];
                                    If Not RowsPcbLibTrackSet(TrackNew, Key, Vals.Strings[F],
                                        XOrg, YOrg, Units, LastLayer) Then Ok := False;
                                End;
                        End;
                        AttachToCurrentFootprint(PcbLib, Footprint, PrimNew);
                    Except
                        Ok := False;
                    End;
                End;
                If Ok Then Inc(Created) Else Inc(Failed);
                V := '';
                If PrimNew <> Nil Then
                    Try V := IntToStr(PrimNew.I_ObjectAddress); Except End;
                If PlainIds And Ok Then
                    Results.Add('{"row":"' + Ids.Strings[K] + '","id":"' + V + '","ok":true}')
                Else
                    Results.Add('{"row":"' + EscapeJsonString(Ids.Strings[K]) + '","id":"' + V
                        + '","ok":' + BoolToJsonStr(Ok) + '}');
            End;
        Finally
            PcbEndEdit(0);
        End;
        RowsProfMark('create');
        SettleCurrentFootprint(0);
        Try PcbLib.Board.ViewManager_FullUpdate; Except End;
        MarkDocDirtyByPath(UsedPath);
        RowsProfMark('settle');

        { fast: "ids", one text per row in the order the rows came ('-' = not }
        { created) and no "results"; else "results", one object a row.       }
        IdsJ := '';
        If Fast Then
        Begin
            IdsJ := '"' + StringReplace(Results.Text, CRLF, '","', -1);
            IdsJ := Copy(IdsJ, 1, Length(IdsJ) - 2);
            Results.Text := '';
        End;
        Result := BuildSuccessResponse(RequestId,
            '{"doc":"pcblib","kind":"' + Kind + '"'
            + ',"footprint":"' + EscapeJsonString(FpName) + '"'
            + ',"like":"' + EscapeJsonString(LikeId) + '"'
            + ',"rows":' + IntToStr(Ids.Count)
            + ',"created":' + IntToStr(Created)
            + ',"failed":' + IntToStr(Failed)
            + ',"fast":' + BoolToJsonStr(Fast)
            + ',"results":[' + RowsJoin(Results) + ']'
            + ',"ids":[' + IdsJ + ']'
            + ',"note":"' + EscapeJsonString(Notes) + '"'
            + RowsProfJson(0) + '}');
    Finally
        Ids.Free;  Texts.Free;  Results.Free;
        RS.Free;  RE.Free;  Keys.Free;  Vals.Free;  Types.Free;
    End;
End;

{..............................................................................}
{ rows.create_rows / rows.delete_rows doc=schlib kind=pin                      }
{                                                                              }
{ A symbol's pins are made in bulk and removed in bulk: a symbol generator      }
{ erases what is there and sends the new set. ONE symbol a call, named by      }
{ every row's ?symbol (create) or by symbol= (delete), found by a walk of the  }
{ library, never by a by-name lookup (RowsSchLib.pas says why).                }
{                                                                              }
{ create: like=<pin id> = every row a copy of that pin with the row's fields   }
{ over it; empty = a new default pin. A row may carry part and mode (0 = every }
{ part / the normal mode); a row without them takes the call's part= / mode=   }
{ (default 1 / 0). functions_from=description gives every pin whose row has   }
{ no functions the function list its description spells ("A/B/C").            }
{ Each pin goes in by the bridge's own route (AddLibSymbolPrim: through the    }
{ library for the symbol on screen, through the component otherwise).          }
{ A new pin's id is its place in the symbol's walk: read the pins afterwards.  }
{                                                                              }
{ delete: every pin of the symbol that part= / mode= / where= select (all      }
{ three optional: none = every pin). Taken out of the component first; what    }
{ is still there after that is taken out of the library (a shown symbol's      }
{ drawn children belong to the library: measured on parameters, AD 25.8).      }
{ The reply counts what a fresh walk no longer finds.                          }
{..............................................................................}

{ The pin table as a create sees it: part and mode may be given. }
Function RowsSchLibPinCreateSpec(Dummy : Integer) : String;
Begin
    Result := StringReplace(RowsSchLibPinSpec(0), '|part:i:r|mode:i:r',
        '|part:i:w|mode:i:w', -1);
End;

{ The one symbol of that exact name (case ignored), by a walk; Nil and a }
{ Problem when there is none. SymPos gets its walk position.             }
Function RowsCreateSymbol(SchLib : ISch_Lib; SymName : String; Var SymPos : String;
    Var Problem : String) : ISch_Component;
Var
    SymKeys, Addrs, Names : TStringList;
Begin
    Result := Nil;
    Problem := '';
    SymPos := '';
    SymKeys := TStringList.Create;
    Addrs := TStringList.Create;
    Names := TStringList.Create;
    Try
        SymKeys.Add(UpperCase(SymName));
        SymPos := RowsSchLibSymbols(SchLib, '', True, SymKeys, Addrs, Names);
        SymPos := '';
        If Addrs.Count = 0 Then
        Begin
            Problem := 'no symbol named "' + SymName + '" in this library';
            Exit;
        End;
        SymPos := Addrs.Strings[0];
        Result := RowsSchLibSymbolAt(SchLib, SymPos);
        If Result = Nil Then Problem := 'the symbol "' + SymName + '" could not be fetched';
    Finally
        SymKeys.Free;  Addrs.Free;  Names.Free;
    End;
End;

{ The pin with that id ("symbol place:pin place") as an UNPLACED COPY; Nil }
{ when there is none.                                                      }
Function RowsCreatePinCopy(SchLib : ISch_Lib; PinId : String) : ISch_Pin;
Var
    Comp : ISch_Component;
    PinIter : ISch_Iterator;
    Pin : ISch_Pin;
    P, Want, N : Integer;
Begin
    Result := Nil;
    P := Pos(':', PinId);
    If P < 2 Then Exit;
    Want := RowsIntOr(Copy(PinId, P + 1, Length(PinId)), 0);
    If Want < 1 Then Exit;
    Comp := RowsSchLibSymbolAt(SchLib, Copy(PinId, 1, P - 1));
    If Comp = Nil Then Exit;
    PinIter := Comp.SchIterator_Create;
    Try
        PinIter.AddFilter_ObjectSet(MkSet(ePin));
        N := 0;
        Pin := PinIter.FirstSchObject;
        While (Pin <> Nil) And (Result = Nil) Do
        Begin
            Inc(N);
            If N = Want Then Result := Pin.Replicate
            Else Pin := PinIter.NextSchObject;
        End;
    Finally
        Comp.SchIterator_Destroy(PinIter);
    End;
End;

Function RowsSchLibPinCreate(Params : String; RequestId : String) : String;
Var
    Spec, Units, LibPath, Problem, Code, SymName, SymPos, LikeId, Notes : String;
    Key, V, Row0, CRLF, FuncFrom, Desc : String;
    SchLib : ISch_Lib;
    Comp : ISch_Component;
    Master, PinNew : ISch_Pin;
    Ids, Texts, SymNames, Writes : TStringList;
    RS, RE, Keys, Vals, Types : TStringList;
    K, S, E, F, I, W0, NRows, Last, Created, Failed : Integer;
    DefPart, DefMode, RowPart, RowMode, N1, N2 : Integer;
    OX, OY, ODes, OName, OId : Integer;
    Uni, MoreGuards, Fast, Eligible, Ok, HasFunc : Boolean;
Begin
    Units := 'coord';
    Spec := RowsSchLibPinCreateSpec(0);
    LikeId := Trim(ExtractJsonValue(Params, 'like'));
    FuncFrom := LowerCase(Trim(ExtractJsonValue(Params, 'functions_from')));
    If (FuncFrom <> '') And (FuncFrom <> 'description') Then
    Begin
        Result := BuildErrorResponse(RequestId, 'BAD_PARAM',
            'functions_from is description or left out, not ' + FuncFrom
            + '; nothing was created');
        Exit;
    End;
    DefPart := RowsIntOr(Trim(ExtractJsonValue(Params, 'part')), 1);
    DefMode := RowsIntOr(Trim(ExtractJsonValue(Params, 'mode')), 0);
    If (DefPart < 0) Or (DefMode < 0) Then
    Begin
        Result := BuildErrorResponse(RequestId, 'BAD_PARAM',
            'part and mode are 0 or more; nothing was created');
        Exit;
    End;

    Ids := TStringList.Create;
    Texts := TStringList.Create;
    SymNames := TStringList.Create;
    RS := TStringList.Create;
    RE := TStringList.Create;
    Keys := TStringList.Create;
    Vals := TStringList.Create;
    Types := TStringList.Create;
    Try
        Problem := RowsTakeRows(Spec, Params, 'symbol',
            Ids, Texts, RS, RE, Keys, Vals, Types, Code);
        If Problem <> '' Then
        Begin
            Result := BuildErrorResponse(RequestId, Code, Problem);
            Exit;
        End;
        NRows := Ids.Count;
        Uni := RowsGuardNames(RS, RE, Keys, Vals, NRows, '?symbol', SymNames, MoreGuards, W0);
        If Not Uni Then
            For K := 0 To NRows - 1 Do
            Begin
                V := RowsFlatValue(Keys, Vals, StrToInt(RS.Strings[K]),
                    StrToInt(RE.Strings[K]), '?symbol');
                If SymNames.IndexOf(V) < 0 Then SymNames.Add(V);
            End;
        If (SymNames.Count <> 1) Or (Trim(SymNames.Strings[0]) = '') Then
        Begin
            Result := BuildErrorResponse(RequestId, 'BAD_ROWS',
                'every row needs the same ?symbol= (one symbol a call; these rows name '
                + IntToStr(SymNames.Count) + '); nothing was created');
            Exit;
        End;
        SymName := SymNames.Strings[0];

        { THE FAST PATH: copies that only take a place, a designator and a  }
        { name, every row of one shape -- a pin column. Columns found once. }
        CRLF := Chr(13) + Chr(10);
        OX := -1;  OY := -1;  ODes := -1;  OName := -1;  OId := -1;
        Eligible := Uni And (Not MoreGuards) And (LikeId <> '') And (FuncFrom = '');
        If Eligible Then
            For F := 0 To W0 - 1 Do
            Begin
                Key := Keys.Strings[F];
                If Key = 'id' Then OId := F
                Else If Key = 'x' Then OX := F
                Else If Key = 'y' Then OY := F
                Else If Key = 'designator' Then ODes := F
                Else If Key = 'name' Then OName := F
                Else If Key <> '?symbol' Then Eligible := False;
            End;
        Fast := Eligible And (OId >= 0);
        RowsProfMark('plan');

        LibPath := ExtractJsonValue(Params, 'library_path');
        SchLib := FocusSchLib(LibPath);
        If SchLib = Nil Then
        Begin
            Result := BuildErrorResponse(RequestId, 'NO_SCHLIB',
                'No schematic library is active and library_path did not resolve');
            Exit;
        End;
        Comp := RowsCreateSymbol(SchLib, SymName, SymPos, Problem);
        If Comp = Nil Then
        Begin
            Result := BuildErrorResponse(RequestId, 'NO_SYMBOL',
                Problem + '; nothing was created');
            Exit;
        End;
        Master := Nil;
        If LikeId <> '' Then
        Begin
            Master := RowsCreatePinCopy(SchLib, LikeId);
            If Master = Nil Then
            Begin
                Result := BuildErrorResponse(RequestId, 'ROWS_REFUSED',
                    'like=' + LikeId + ': no pin with that id; nothing was created; '
                    + 'read the pins again');
                Exit;
            End;
        End
        Else
            Master := SchServer.SchObjectFactory(ePin, eCreate_Default);
        RowsProfMark('find');

        Created := 0;
        Failed := 0;
        Notes := '';
        Last := NRows - 1;
        SchBeginEdit(SchLib, '');
        Try
            If Fast Then
            Begin
                For I := 0 To Last Do
                Begin
                    S := I * W0;
                    Ok := True;
                    Try
                        If I = Last Then PinNew := Master
                        Else PinNew := Master.Replicate;
                        N1 := 0;  N2 := 0;
                        If OX >= 0 Then Ok := RowsFastInt(Vals.Strings[S + OX], True, N1);
                        If Ok And (OY >= 0) Then Ok := RowsFastInt(Vals.Strings[S + OY], True, N2);
                        If Ok Then
                        Begin
                            PinNew.OwnerPartId := DefPart;
                            PinNew.OwnerPartDisplayMode := DefMode;
                            If (OX >= 0) And (OY >= 0) Then PinNew.Location := Point(N1, N2);
                            If ODes >= 0 Then PinNew.Designator := Vals.Strings[S + ODes];
                            If OName >= 0 Then PinNew.Name := Vals.Strings[S + OName];
                            AddLibSymbolPrim(SchLib, Comp, PinNew);
                        End;
                    Except
                        Ok := False;
                    End;
                    If Ok Then Inc(Created)
                    Else
                    Begin
                        Inc(Failed);
                        Notes := Notes + 'row ' + Vals.Strings[S + OId] + ': not created;';
                    End;
                End;
            End
            Else
            For K := 0 To Last Do
            Begin
                S := StrToInt(RS.Strings[K]);
                E := StrToInt(RE.Strings[K]);
                Ok := True;
                Try
                    If K = Last Then PinNew := Master
                    Else PinNew := Master.Replicate;
                    RowPart := DefPart;
                    RowMode := DefMode;
                    HasFunc := False;
                    Desc := '';
                    Writes := RowsSchLibPinOrder(Keys, S, E);
                    Try
                        For I := 0 To Writes.Count - 1 Do
                        Begin
                            F := StrToInt(Writes.Strings[I]);
                            Key := Keys.Strings[F];
                            V := Vals.Strings[F];
                            If Key = 'part' Then RowPart := RowsIntOr(V, DefPart)
                            Else If Key = 'mode' Then RowMode := RowsIntOr(V, DefMode)
                            Else
                            Begin
                                If Key = 'functions' Then HasFunc := True;
                                If Key = 'description' Then Desc := V;
                                If Not RowsSchLibPinSet(PinNew, Key, V, Units) Then
                                Begin
                                    Ok := False;
                                    Notes := Notes + 'row ' + Ids.Strings[K] + ': ' + Key
                                        + ' was not written;';
                                End;
                            End;
                        End;
                    Finally
                        Writes.Free;
                    End;
                    { the function list a description spells, when the row gave none }
                    If (FuncFrom = 'description') And (Not HasFunc) And (Pos('/', Desc) > 0) Then
                        If Not RowsSchLibPinSet(PinNew, 'functions', Desc, Units) Then
                        Begin
                            Ok := False;
                            Notes := Notes + 'row ' + Ids.Strings[K]
                                + ': the functions were not written;';
                        End;
                    PinNew.OwnerPartId := RowPart;
                    PinNew.OwnerPartDisplayMode := RowMode;
                    AddLibSymbolPrim(SchLib, Comp, PinNew);
                Except
                    Ok := False;
                    Notes := Notes + 'row ' + Ids.Strings[K] + ': raised;';
                End;
                If Ok Then Inc(Created) Else Inc(Failed);
            End;
        Finally
            SchEndEdit(SchLib, 'Edit');
        End;
        RowsProfMark('create');
        Try SchLib.GraphicallyInvalidate; Except End;
        MarkLibDirty(SchLib);
        RowsProfMark('settle');

        Result := BuildSuccessResponse(RequestId,
            '{"doc":"schlib","kind":"pin"'
            + ',"symbol":"' + EscapeJsonString(SymName) + '"'
            + ',"like":"' + EscapeJsonString(LikeId) + '"'
            + ',"rows":' + IntToStr(NRows)
            + ',"created":' + IntToStr(Created)
            + ',"failed":' + IntToStr(Failed)
            + ',"fast":' + BoolToJsonStr(Fast)
            + ',"results":[],"ids":[]'
            + ',"note":"' + EscapeJsonString(Notes) + '"'
            + RowsProfJson(0) + '}');
    Finally
        Ids.Free;  Texts.Free;  SymNames.Free;
        RS.Free;  RE.Free;  Keys.Free;  Vals.Free;  Types.Free;
    End;
End;

{ The pins of a symbol that part / mode / the conditions select, into Found }
{ (a new list every call, never freed: it holds Altium's objects). WantPart }
{ / WantMode -1 = any. Returns how many.                                    }
Function RowsCreatePinsOf(Comp : ISch_Component; SymName : String; WantPart : Integer;
    WantMode : Integer; CF : TStringList; CO : TStringList; CV : TStringList;
    CT : TStringList; NConds : Integer; Var Found : TInterfaceList) : Integer;
Var
    PinIter : ISch_Iterator;
    Pin : ISch_Pin;
    Keep : Boolean;
    I : Integer;
    Have : String;
Begin
    Found := TInterfaceList.Create;
    PinIter := Comp.SchIterator_Create;
    Try
        PinIter.AddFilter_ObjectSet(MkSet(ePin));
        Pin := PinIter.FirstSchObject;
        While Pin <> Nil Do
        Begin
            Keep := True;
            If WantPart >= 0 Then Keep := Pin.OwnerPartId = WantPart;
            If Keep And (WantMode >= 0) Then Keep := Pin.OwnerPartDisplayMode = WantMode;
            I := 0;
            While Keep And (I < NConds) Do
            Begin
                Have := RowsSchLibPinGet(Pin, RowsCol(CF, I), '', SymName, 'coord');
                Keep := RowsCondHolds(RowsCol(CT, I), Have, RowsCol(CO, I), RowsCol(CV, I));
                Inc(I);
            End;
            If Keep Then Found.Add(Pin);
            Pin := PinIter.NextSchObject;
        End;
    Finally
        Comp.SchIterator_Destroy(PinIter);
    End;
    Result := Found.Count;
End;

Function RowsSchLibPinDelete(Params : String; RequestId : String) : String;
Var
    LibPath, Problem, SymName, SymPos, PartS, ModeS, Route : String;
    SchLib : ISch_Lib;
    Comp : ISch_Component;
    Found : TInterfaceList;
    Pin : ISch_Pin;
    Conds, CF, CO, CV, CT : TStringList;
    WantPart, WantMode, Before, Remain, J, NConds : Integer;
Begin
    SymName := Trim(ExtractJsonValue(Params, 'symbol'));
    If SymName = '' Then
    Begin
        Result := BuildErrorResponse(RequestId, 'MISSING_PARAMS',
            'symbol (the exact name) is required; nothing was removed');
        Exit;
    End;
    PartS := Trim(ExtractJsonValue(Params, 'part'));
    ModeS := Trim(ExtractJsonValue(Params, 'mode'));
    If ((PartS <> '') And (Not RowsIntStr(PartS))) Or ((ModeS <> '') And (Not RowsIntStr(ModeS))) Then
    Begin
        Result := BuildErrorResponse(RequestId, 'BAD_PARAM',
            'part and mode are whole numbers or left out; nothing was removed');
        Exit;
    End;
    WantPart := RowsIntOr(PartS, -1);
    WantMode := RowsIntOr(ModeS, -1);
    Conds := Nil;
    CF := Nil;  CO := Nil;  CV := Nil;  CT := Nil;
    Try
        Conds := RowsCompileWhere(RowsSchLibPinSpec(0), ExtractJsonValue(Params, 'where'), Problem);
        If Problem <> '' Then
        Begin
            Result := BuildErrorResponse(RequestId, 'BAD_WHERE',
                Problem + '; nothing was removed');
            Exit;
        End;
        CF := RowsColumn(Conds, 0);
        CO := RowsColumn(Conds, 1);
        CV := RowsColumn(Conds, 2);
        CT := RowsColumn(Conds, 3);
        NConds := Conds.Count;
        LibPath := ExtractJsonValue(Params, 'library_path');
        SchLib := FocusSchLib(LibPath);
        If SchLib = Nil Then
        Begin
            Result := BuildErrorResponse(RequestId, 'NO_SCHLIB',
                'No schematic library is active and library_path did not resolve');
            Exit;
        End;
        Comp := RowsCreateSymbol(SchLib, SymName, SymPos, Problem);
        If Comp = Nil Then
        Begin
            Result := BuildErrorResponse(RequestId, 'NO_SYMBOL',
                Problem + '; nothing was removed');
            Exit;
        End;
        RowsProfMark('open');
        Before := RowsCreatePinsOf(Comp, SymName, WantPart, WantMode, CF, CO, CV, CT,
            NConds, Found);
        RowsProfMark('find');
        Route := 'none';
        Remain := Before;
        If Before > 0 Then
        Begin
            { 1. out of the component }
            Route := 'component';
            SchBeginEdit(SchLib, '');
            Try
                For J := 0 To Found.Count - 1 Do
                Begin
                    Pin := Found.Items[J];
                    Try
                        Comp.RemoveSchObject(Pin);
                        SchRegisterObject(Comp, Pin);
                    Except
                        { not lost: the fresh walk after the edit counts what stayed }
                    End;
                End;
            Finally
                SchEndEdit(SchLib, 'Edit');
            End;
            Remain := RowsCreatePinsOf(Comp, SymName, WantPart, WantMode, CF, CO, CV, CT,
                NConds, Found);
            If Remain > 0 Then
            Begin
                { 2. what the component kept is the library's to remove }
                Route := 'component, then library';
                SchBeginEdit(SchLib, '');
                Try
                    For J := 0 To Found.Count - 1 Do
                    Begin
                        Pin := Found.Items[J];
                        Try SchLib.RemoveSchObject(Pin); Except { counted by the fresh walk below } End;
                    End;
                Finally
                    SchEndEdit(SchLib, 'Edit');
                End;
                Remain := RowsCreatePinsOf(Comp, SymName, WantPart, WantMode, CF, CO, CV, CT,
                    NConds, Found);
            End;
            Try SchLib.GraphicallyInvalidate; Except End;
            MarkLibDirty(SchLib);
        End;
        RowsProfMark('remove');
        Result := BuildSuccessResponse(RequestId,
            '{"doc":"schlib","kind":"pin"'
            + ',"symbol":"' + EscapeJsonString(SymName) + '"'
            + ',"matched":' + IntToStr(Before)
            + ',"removed":' + IntToStr(Before - Remain)
            + ',"left":' + IntToStr(Remain)
            + ',"route":"' + Route + '"'
            + RowsProfJson(0) + '}');
    Finally
        If Conds <> Nil Then Conds.Free;
        If CF <> Nil Then CF.Free;
        If CO <> Nil Then CO.Free;
        If CV <> Nil Then CV.Free;
        If CT <> Nil Then CT.Free;
    End;
End;

{..............................................................................}
{ rows.create_rows / rows.delete_rows doc=sch|schlib                           }
{ kind=line|polyline|arc|polygon|rectangle|text|frame (a text frame)           }
{                                                                              }
{ DRAWINGS ARE ERASED AND MADE AGAIN, not edited: a table, a logo, a symbol's  }
{ art. Create makes one new object a row (Altium's default object with the    }
{ row's fields over it) on a sheet, or in ONE symbol of a library, where a     }
{ row may carry part and mode. Delete removes the objects of one kind that    }
{ the conditions select: on a sheet the first level only (never a template's  }
{ or a part's children) and never everything unless all=true says so; in a    }
{ library one named symbol, part and mode optional. The reply counts what a   }
{ fresh walk no longer finds.                                                  }
{..............................................................................}

{ The drawing table as a create sees it: in a library part and mode may be given. }
Function RowsSGCreateSpec(Doc : String; Kind : String) : String;
Begin
    Result := StringReplace(RowsSGSpec(Doc, Kind), '|part:i:r|mode:i:r',
        '|part:i:w|mode:i:w', -1);
End;

Function RowsSGCreate(Doc : String; Kind : String; Params : String;
    RequestId : String) : String;
Var
    Spec, Problem, Code, SymName, SymPos, Path, Notes, Key, V, Need : String;
    SchLib : ISch_Lib;
    Sheet : ISch_Document;
    Comp : ISch_Component;
    Obj : ISch_GraphicalObject;
    Ln : ISch_Line;
    Rect : ISch_Rectangle;
    TF : ISch_TextFrame;
    RR : ISch_RoundRectangle;
    Ids, Texts, SymNames, RS, RE, Keys, Vals, Types : TStringList;
    K, S, E, F, NRows, Created, Failed, ObjId : Integer;
    DefPart, DefMode, RowPart, RowMode, XA, YA, XB, YB : Integer;
    HasA, HasB, Ok, OnSheet : Boolean;
Begin
    OnSheet := Doc = 'sch';
    ObjId := RowsSGObjectId(Kind);
    Spec := RowsSGCreateSpec(Doc, Kind);
    DefPart := RowsIntOr(Trim(ExtractJsonValue(Params, 'part')), 1);
    DefMode := RowsIntOr(Trim(ExtractJsonValue(Params, 'mode')), 0);
    If (DefPart < 0) Or (DefMode < 0) Then
    Begin
        Result := BuildErrorResponse(RequestId, 'BAD_PARAM',
            'part and mode are 0 or more; nothing was created');
        Exit;
    End;

    Ids := TStringList.Create;
    Texts := TStringList.Create;
    SymNames := TStringList.Create;
    RS := TStringList.Create;
    RE := TStringList.Create;
    Keys := TStringList.Create;
    Vals := TStringList.Create;
    Types := TStringList.Create;
    Try
        If OnSheet Then Need := '' Else Need := 'symbol';
        Problem := RowsTakeRows(Spec, Params, Need,
            Ids, Texts, RS, RE, Keys, Vals, Types, Code);
        If Problem <> '' Then
        Begin
            Result := BuildErrorResponse(RequestId, Code, Problem);
            Exit;
        End;
        NRows := Ids.Count;
        SchLib := Nil;
        Sheet := Nil;
        Comp := Nil;
        SymName := '';
        If OnSheet Then
        Begin
            Path := Trim(ExtractJsonValue(Params, 'document_path'));
            Sheet := RowsSGSheet(Path);
            If Sheet = Nil Then
            Begin
                Result := BuildErrorResponse(RequestId, 'NO_SCHDOC',
                    'No schematic sheet is in front and document_path did not name an '
                    + 'open one; nothing was created');
                Exit;
            End;
        End
        Else
        Begin
            For K := 0 To NRows - 1 Do
            Begin
                V := RowsFlatValue(Keys, Vals, StrToInt(RS.Strings[K]),
                    StrToInt(RE.Strings[K]), '?symbol');
                If SymNames.IndexOf(V) < 0 Then SymNames.Add(V);
            End;
            If (SymNames.Count <> 1) Or (Trim(SymNames.Strings[0]) = '') Then
            Begin
                Result := BuildErrorResponse(RequestId, 'BAD_ROWS',
                    'every row needs the same ?symbol= (one symbol a call; these rows name '
                    + IntToStr(SymNames.Count) + '); nothing was created');
                Exit;
            End;
            SymName := SymNames.Strings[0];
            Path := ExtractJsonValue(Params, 'library_path');
            SchLib := FocusSchLib(Path);
            If SchLib = Nil Then
            Begin
                Result := BuildErrorResponse(RequestId, 'NO_SCHLIB',
                    'No schematic library is active and library_path did not resolve');
                Exit;
            End;
            Comp := RowsCreateSymbol(SchLib, SymName, SymPos, Problem);
            If Comp = Nil Then
            Begin
                Result := BuildErrorResponse(RequestId, 'NO_SYMBOL',
                    Problem + '; nothing was created');
                Exit;
            End;
        End;
        RowsProfMark('find');

        Created := 0;
        Failed := 0;
        Notes := '';
        If OnSheet Then SchBeginEdit(Sheet, '') Else SchBeginEdit(SchLib, '');
        Try
            For K := 0 To NRows - 1 Do
            Begin
                S := StrToInt(RS.Strings[K]);
                E := StrToInt(RE.Strings[K]);
                Ok := True;
                Try
                    Obj := SchServer.SchObjectFactory(ObjId, eCreate_Default);
                    RowPart := DefPart;
                    RowMode := DefMode;
                    HasA := False;
                    HasB := False;
                    XA := 0;  YA := 0;  XB := 0;  YB := 0;
                    For F := S To E - 1 Do
                        If RowsFlatWrites(Keys, F) Then
                        Begin
                            Key := Keys.Strings[F];
                            V := Vals.Strings[F];
                            If Key = 'part' Then RowPart := RowsIntOr(V, DefPart)
                            Else If Key = 'mode' Then RowMode := RowsIntOr(V, DefMode)
                            { the two points are written whole, once, after the loop }
                            Else If (Key = 'x1') Or (Key = 'x') Then
                            Begin
                                XA := RowsCoord(V, 'coord');
                                HasA := True;
                            End
                            Else If (Key = 'y1') Or (Key = 'y') Then
                            Begin
                                YA := RowsCoord(V, 'coord');
                                HasA := True;
                            End
                            Else If Key = 'x2' Then
                            Begin
                                XB := RowsCoord(V, 'coord');
                                HasB := True;
                            End
                            Else If Key = 'y2' Then
                            Begin
                                YB := RowsCoord(V, 'coord');
                                HasB := True;
                            End
                            Else If Not RowsSGSet(Obj, Kind, Key, V) Then
                            Begin
                                Ok := False;
                                Notes := Notes + 'row ' + Ids.Strings[K] + ': ' + Key
                                    + ' was not written;';
                            End;
                        End;
                    If HasA Then Obj.Location := Point(XA, YA);
                    If HasB Then
                    Begin
                        If Kind = 'line' Then
                        Begin
                            Ln := Obj;
                            Ln.Corner := Point(XB, YB);
                        End
                        Else If Kind = 'rectangle' Then
                        Begin
                            Rect := Obj;
                            Rect.Corner := Point(XB, YB);
                        End
                        Else If Kind = 'frame' Then
                        Begin
                            TF := Obj;
                            TF.Corner := Point(XB, YB);
                        End
                        Else If Kind = 'round_rectangle' Then
                        Begin
                            RR := Obj;
                            RR.Corner := Point(XB, YB);
                        End;
                    End;
                    If OnSheet Then
                        Sheet.RegisterSchObjectInContainer(Obj)
                    Else
                    Begin
                        Obj.OwnerPartId := RowPart;
                        Obj.OwnerPartDisplayMode := RowMode;
                        AddLibSymbolPrim(SchLib, Comp, Obj);
                    End;
                Except
                    Ok := False;
                    Notes := Notes + 'row ' + Ids.Strings[K] + ': raised;';
                End;
                If Ok Then Inc(Created) Else Inc(Failed);
            End;
        Finally
            If OnSheet Then SchEndEdit(Sheet, 'Edit') Else SchEndEdit(SchLib, 'Edit');
        End;
        RowsProfMark('create');
        If OnSheet Then
        Begin
            Try Sheet.GraphicallyInvalidate; Except End;
            MarkDocDirtyByPath(Sheet.DocumentName);
        End
        Else
        Begin
            Try SchLib.GraphicallyInvalidate; Except End;
            MarkLibDirty(SchLib);
        End;
        RowsProfMark('settle');

        Result := BuildSuccessResponse(RequestId,
            '{"doc":"' + Doc + '","kind":"' + Kind + '"'
            + ',"symbol":"' + EscapeJsonString(SymName) + '"'
            + ',"rows":' + IntToStr(NRows)
            + ',"created":' + IntToStr(Created)
            + ',"failed":' + IntToStr(Failed)
            + ',"results":[],"ids":[]'
            + ',"note":"' + EscapeJsonString(Notes) + '"'
            + RowsProfJson(0) + '}');
    Finally
        Ids.Free;  Texts.Free;  SymNames.Free;
        RS.Free;  RE.Free;  Keys.Free;  Vals.Free;  Types.Free;
    End;
End;

{ The drawing objects of one kind in a container that part / mode / the     }
{ conditions select, into Found (a new list every call, never freed: it     }
{ holds Altium's objects). WantPart / WantMode -1 = any. Returns how many.  }
Function RowsSGFind(Container : ISch_BasicContainer; ObjId : Integer; OnSheet : Boolean;
    Kind : String; SymName : String; WantPart : Integer; WantMode : Integer;
    CF : TStringList; CO : TStringList; CV : TStringList; CT : TStringList;
    NConds : Integer; Var Found : TInterfaceList) : Integer;
Var
    Iter : ISch_Iterator;
    Obj : ISch_GraphicalObject;
    Keep : Boolean;
    I : Integer;
    Have : String;
Begin
    Found := TInterfaceList.Create;
    Iter := RowsSGIter(Container, ObjId, OnSheet);
    Try
        Obj := Iter.FirstSchObject;
        While Obj <> Nil Do
        Begin
            Keep := True;
            If WantPart >= 0 Then Keep := Obj.OwnerPartId = WantPart;
            If Keep And (WantMode >= 0) Then Keep := Obj.OwnerPartDisplayMode = WantMode;
            I := 0;
            While Keep And (I < NConds) Do
            Begin
                Have := RowsSGGet(Obj, Kind, RowsCol(CF, I), '', SymName);
                Keep := RowsCondHolds(RowsCol(CT, I), Have, RowsCol(CO, I), RowsCol(CV, I));
                Inc(I);
            End;
            If Keep Then Found.Add(Obj);
            Obj := Iter.NextSchObject;
        End;
    Finally
        Container.SchIterator_Destroy(Iter);
    End;
    Result := Found.Count;
End;

Function RowsSGDelete(Doc : String; Kind : String; Params : String;
    RequestId : String) : String;
Var
    Path, Problem, SymName, SymPos, PartS, ModeS, Route, Everything : String;
    SchLib : ISch_Lib;
    Sheet : ISch_Document;
    Comp : ISch_Component;
    Container : ISch_BasicContainer;
    Found : TInterfaceList;
    Obj : ISch_GraphicalObject;
    Conds, CF, CO, CV, CT : TStringList;
    WantPart, WantMode, Before, Remain, J, NConds, ObjId : Integer;
    OnSheet : Boolean;
Begin
    OnSheet := Doc = 'sch';
    ObjId := RowsSGObjectId(Kind);
    SymName := Trim(ExtractJsonValue(Params, 'symbol'));
    If (Not OnSheet) And (SymName = '') Then
    Begin
        Result := BuildErrorResponse(RequestId, 'MISSING_PARAMS',
            'symbol (the exact name) is required; nothing was removed');
        Exit;
    End;
    PartS := Trim(ExtractJsonValue(Params, 'part'));
    ModeS := Trim(ExtractJsonValue(Params, 'mode'));
    If ((PartS <> '') And (Not RowsIntStr(PartS))) Or ((ModeS <> '') And (Not RowsIntStr(ModeS))) Then
    Begin
        Result := BuildErrorResponse(RequestId, 'BAD_PARAM',
            'part and mode are whole numbers or left out; nothing was removed');
        Exit;
    End;
    WantPart := -1;
    WantMode := -1;
    If Not OnSheet Then
    Begin
        WantPart := RowsIntOr(PartS, -1);
        WantMode := RowsIntOr(ModeS, -1);
    End;
    Everything := LowerCase(Trim(ExtractJsonValue(Params, 'all')));
    Conds := Nil;
    CF := Nil;  CO := Nil;  CV := Nil;  CT := Nil;
    Try
        Conds := RowsCompileWhere(RowsSGSpec(Doc, Kind), ExtractJsonValue(Params, 'where'), Problem);
        If Problem <> '' Then
        Begin
            Result := BuildErrorResponse(RequestId, 'BAD_WHERE',
                Problem + '; nothing was removed');
            Exit;
        End;
        CF := RowsColumn(Conds, 0);
        CO := RowsColumn(Conds, 1);
        CV := RowsColumn(Conds, 2);
        CT := RowsColumn(Conds, 3);
        NConds := Conds.Count;
        { a sheet holds other people's drawings: no condition means nothing, }
        { unless the caller says all                                         }
        If OnSheet And (NConds = 0) And (Everything <> 'true') Then
        Begin
            Result := BuildErrorResponse(RequestId, 'MISSING_PARAMS',
                'on a sheet give where= (which ' + Kind + ' objects), or all=true for '
                + 'every one of the kind; nothing was removed');
            Exit;
        End;
        SchLib := Nil;
        Sheet := Nil;
        Comp := Nil;
        If OnSheet Then
        Begin
            Path := Trim(ExtractJsonValue(Params, 'document_path'));
            Sheet := RowsSGSheet(Path);
            If Sheet = Nil Then
            Begin
                Result := BuildErrorResponse(RequestId, 'NO_SCHDOC',
                    'No schematic sheet is in front and document_path did not name an '
                    + 'open one; nothing was removed');
                Exit;
            End;
            Container := Sheet;
        End
        Else
        Begin
            Path := ExtractJsonValue(Params, 'library_path');
            SchLib := FocusSchLib(Path);
            If SchLib = Nil Then
            Begin
                Result := BuildErrorResponse(RequestId, 'NO_SCHLIB',
                    'No schematic library is active and library_path did not resolve');
                Exit;
            End;
            Comp := RowsCreateSymbol(SchLib, SymName, SymPos, Problem);
            If Comp = Nil Then
            Begin
                Result := BuildErrorResponse(RequestId, 'NO_SYMBOL',
                    Problem + '; nothing was removed');
                Exit;
            End;
            Container := Comp;
        End;
        RowsProfMark('open');
        Before := RowsSGFind(Container, ObjId, OnSheet, Kind, SymName, WantPart, WantMode,
            CF, CO, CV, CT, NConds, Found);
        RowsProfMark('find');
        Route := 'none';
        Remain := Before;
        If (Before > 0) And OnSheet Then
        Begin
            Route := 'sheet';
            SchBeginEdit(Sheet, '');
            Try
                For J := 0 To Found.Count - 1 Do
                Begin
                    Obj := Found.Items[J];
                    Try
                        Sheet.RemoveSchObject(Obj);
                        SchRegisterObject(Sheet, Obj);
                    Except
                        { not lost: the fresh walk after the edit counts what stayed }
                    End;
                End;
            Finally
                SchEndEdit(Sheet, 'Edit');
            End;
            Remain := RowsSGFind(Container, ObjId, OnSheet, Kind, SymName, WantPart, WantMode,
                CF, CO, CV, CT, NConds, Found);
            Try Sheet.GraphicallyInvalidate; Except End;
            MarkDocDirtyByPath(Sheet.DocumentName);
        End
        Else If Before > 0 Then
        Begin
            { 1. out of the component }
            Route := 'component';
            SchBeginEdit(SchLib, '');
            Try
                For J := 0 To Found.Count - 1 Do
                Begin
                    Obj := Found.Items[J];
                    Try
                        Comp.RemoveSchObject(Obj);
                        SchRegisterObject(Comp, Obj);
                    Except
                        { not lost: the fresh walk after the edit counts what stayed }
                    End;
                End;
            Finally
                SchEndEdit(SchLib, 'Edit');
            End;
            Remain := RowsSGFind(Container, ObjId, OnSheet, Kind, SymName, WantPart, WantMode,
                CF, CO, CV, CT, NConds, Found);
            If Remain > 0 Then
            Begin
                { 2. what the component kept is the library's to remove (a  }
                { shown symbol's drawn children: measured on pins, AD 26.12) }
                Route := 'component, then library';
                SchBeginEdit(SchLib, '');
                Try
                    For J := 0 To Found.Count - 1 Do
                    Begin
                        Obj := Found.Items[J];
                        Try SchLib.RemoveSchObject(Obj); Except { counted by the fresh walk below } End;
                    End;
                Finally
                    SchEndEdit(SchLib, 'Edit');
                End;
                Remain := RowsSGFind(Container, ObjId, OnSheet, Kind, SymName, WantPart,
                    WantMode, CF, CO, CV, CT, NConds, Found);
            End;
            Try SchLib.GraphicallyInvalidate; Except End;
            MarkLibDirty(SchLib);
        End;
        RowsProfMark('remove');
        Result := BuildSuccessResponse(RequestId,
            '{"doc":"' + Doc + '","kind":"' + Kind + '"'
            + ',"symbol":"' + EscapeJsonString(SymName) + '"'
            + ',"matched":' + IntToStr(Before)
            + ',"removed":' + IntToStr(Before - Remain)
            + ',"left":' + IntToStr(Remain)
            + ',"route":"' + Route + '"'
            + RowsProfJson(0) + '}');
    Finally
        If Conds <> Nil Then Conds.Free;
        If CF <> Nil Then CF.Free;
        If CO <> Nil Then CO.Free;
        If CV <> Nil Then CV.Free;
        If CT <> Nil Then CT.Free;
    End;
End;

{..............................................................................}
{ rows.delete_rows doc=pcblib kind=track|arc|text|region|fill                  }
{                                                                              }
{ The objects of one kind in ONE footprint that layer=, bounds= and the        }
{ conditions select. bounds = x1,y1,x2,y2 from the footprint origin: an object }
{ whose drawn box overlaps or touches it, as the board's bounds scope takes.   }
{ The route is the one Lib_DeleteFootprintPrimitives proved: the               }
{ footprint must NOT be current while it loses objects (the library board      }
{ writes the current footprint back at the next switch), so another footprint  }
{ -- a temporary one in a one-footprint library -- holds the editor meanwhile; }
{ one match a pass, removed while its iterator is still open. The reply counts }
{ what a fresh walk no longer finds.                                           }
{..............................................................................}

{ The table of a footprint kind a removal reads its conditions against. }
Function RowsPcbLibDeleteSpec(Kind : String) : String;
Begin
    If Kind = 'track' Then Result := RowsPcbLibTrackSpec(0)
    Else Result := RowsPcbLibMoreSpec(Kind);
End;

{ Whether a footprint object is one the removal asked for. }
Function RowsPcbLibDeleteKeeps(Prim : IPCB_Primitive; Kind : String; WantLayer : TLayer;
    CF : TStringList; CO : TStringList; CV : TStringList; CT : TStringList;
    NConds : Integer; FpName : String; XOrg : Integer; YOrg : Integer;
    Board : IPCB_Board; HasBounds : Boolean; BL : Integer; BB : Integer;
    BR : Integer; BT : Integer) : Boolean;
Var
    Track : IPCB_Track;
    Have, Field : String;
    Rect : TCoordRect;
    I, L, B, R, T : Integer;
Begin
    Result := False;
    Try
        If WantLayer <> eNoLayer Then
            If Prim.Layer <> WantLayer Then Exit;
        If HasBounds Then
        Begin
            Rect := Prim.BoundingRectangle;
            L := Rect.Left - XOrg;
            B := Rect.Bottom - YOrg;
            R := Rect.Right - XOrg;
            T := Rect.Top - YOrg;
            If Not RowsBoxesTouch(L, B, R, T, BL, BB, BR, BT) Then Exit;
        End;
        Result := True;
        I := 0;
        While Result And (I < NConds) Do
        Begin
            Field := RowsCol(CF, I);
            If Kind = 'track' Then
            Begin
                Track := Prim;
                Have := RowsPcbLibTrackGet(Track, Field, FpName, '', XOrg, YOrg, 'coord', Board);
            End
            Else
                Have := RowsPcbLibMoreGet(Prim, Kind, Field, FpName, '', XOrg, YOrg, 'coord', Board);
            Result := RowsCondHolds(RowsCol(CT, I), Have, RowsCol(CO, I), RowsCol(CV, I));
            Inc(I);
        End;
    Except
        Result := False;
    End;
End;

{ How many objects of the footprint the removal asks for. }
Function RowsPcbLibDeleteCount(Target : IPCB_LibComponent; ObjKind : Integer; Kind : String;
    WantLayer : TLayer; CF : TStringList; CO : TStringList; CV : TStringList;
    CT : TStringList; NConds : Integer; FpName : String; XOrg : Integer; YOrg : Integer;
    Board : IPCB_Board; HasBounds : Boolean; BL : Integer; BB : Integer;
    BR : Integer; BT : Integer) : Integer;
Var
    GrpIter : IPCB_GroupIterator;
    Prim : IPCB_Primitive;
Begin
    Result := 0;
    GrpIter := Target.GroupIterator_Create;
    Try
        GrpIter.AddFilter_ObjectSet(MkSet(ObjKind));
        Prim := GrpIter.FirstPCBObject;
        While Prim <> Nil Do
        Begin
            If RowsPcbLibDeleteKeeps(Prim, Kind, WantLayer, CF, CO, CV, CT, NConds, FpName,
                XOrg, YOrg, Board, HasBounds, BL, BB, BR, BT) Then Inc(Result);
            Prim := GrpIter.NextPCBObject;
        End;
    Finally
        Target.GroupIterator_Destroy(GrpIter);
    End;
End;

Function RowsPcbLibDelete(Kind : String; Params : String; RequestId : String) : String;
Var
    LibPath, UsedPath, Problem, FpName, LayerStr, BoundsStr : String;
    PcbLib : IPCB_Library;
    Target, Holder : IPCB_LibComponent;
    LibBoard : IPCB_Board;
    GrpIter : IPCB_GroupIterator;
    Prim : IPCB_Primitive;
    Conds, CF, CO, CV, CT : TStringList;
    WantLayer : TLayer;
    ObjKind, XOrg, YOrg, Before, Remain, NConds, Pass : Integer;
    BL, BB, BR, BT : Integer;
    WasCurrent, TempMade, Hit, Go, HasBounds : Boolean;
Begin
    If Kind = 'arc' Then ObjKind := eArcObject
    Else If Kind = 'text' Then ObjKind := eTextObject
    Else If Kind = 'region' Then ObjKind := eRegionObject
    Else If Kind = 'fill' Then ObjKind := eFillObject
    Else ObjKind := eTrackObject;
    FpName := Trim(ExtractJsonValue(Params, 'footprint'));
    If FpName = '' Then
    Begin
        Result := BuildErrorResponse(RequestId, 'MISSING_PARAMS',
            'footprint (the exact name) is required; nothing was removed');
        Exit;
    End;
    HasBounds := False;
    BL := 0;  BB := 0;  BR := 0;  BT := 0;
    BoundsStr := Trim(ExtractJsonValue(Params, 'bounds'));
    If BoundsStr <> '' Then
    Begin
        Problem := RowsParseBounds(BoundsStr, 'coord', BL, BB, BR, BT);
        If Problem <> '' Then
        Begin
            Result := BuildErrorResponse(RequestId, 'BAD_SCOPE',
                Problem + '; nothing was removed');
            Exit;
        End;
        HasBounds := True;
    End;
    Conds := Nil;
    CF := Nil;  CO := Nil;  CV := Nil;  CT := Nil;
    Try
        Conds := RowsCompileWhere(RowsPcbLibDeleteSpec(Kind), ExtractJsonValue(Params, 'where'), Problem);
        If Problem <> '' Then
        Begin
            Result := BuildErrorResponse(RequestId, 'BAD_WHERE',
                Problem + '; nothing was removed');
            Exit;
        End;
        CF := RowsColumn(Conds, 0);
        CO := RowsColumn(Conds, 1);
        CV := RowsColumn(Conds, 2);
        CT := RowsColumn(Conds, 3);
        NConds := Conds.Count;
        LibPath := ExtractJsonValue(Params, 'library_path');
        PcbLib := RowsOpenPcbLib(LibPath, UsedPath, Problem);
        If PcbLib = Nil Then
        Begin
            Result := BuildErrorResponse(RequestId, 'NO_PCBLIB', Problem);
            Exit;
        End;
        Target := PcbLibTarget(PcbLib, FpName, Problem);
        If Target = Nil Then
        Begin
            Result := BuildErrorResponse(RequestId, 'NO_FOOTPRINT',
                Problem + '; nothing was removed');
            Exit;
        End;
        LibBoard := PcbLib.Board;
        WantLayer := eNoLayer;
        LayerStr := Trim(ExtractJsonValue(Params, 'layer'));
        If LayerStr <> '' Then
        Begin
            WantLayer := ResolveLayerId(LibBoard, LayerStr);
            If WantLayer = eNoLayer Then
            Begin
                Result := BuildErrorResponse(RequestId, 'BAD_LAYER',
                    'No layer named "' + LayerStr + '" in this library; nothing was removed');
                Exit;
            End;
        End;
        RowsProfMark('open');

        WasCurrent := IsCurrentFootprint(PcbLib, Target);
        TempMade := False;
        Holder := Nil;
        If WasCurrent Then
        Begin
            Holder := FootprintToHoldFocus(PcbLib, Target, TempMade);
            PcbLib.SetState_CurrentComponent(Holder);
        End;
        { the origin as the objects stand NOW, off screen: read while the       }
        { footprint was still current it is the library board's (50000 mil),     }
        { while its objects have gone back to the footprint's own frame -- every }
        { coordinate condition and box would be 50000 mil off (seen live).       }
        XOrg := 0;  YOrg := 0;
        Try XOrg := Target.X; Except End;
        Try YOrg := Target.Y; Except End;
        Before := 0;
        Remain := 0;
        Try
            Before := RowsPcbLibDeleteCount(Target, ObjKind, Kind, WantLayer, CF, CO, CV, CT,
                NConds, FpName, XOrg, YOrg, LibBoard,
                HasBounds, BL, BB, BR, BT);
            RowsProfMark('find');
            PcbBeginEdit(0);
            Try
                Go := Before > 0;
                Pass := 0;
                While Go And (Pass < Before + 5) Do
                Begin
                    Inc(Pass);
                    Hit := False;
                    GrpIter := Target.GroupIterator_Create;
                    Try
                        GrpIter.AddFilter_ObjectSet(MkSet(ObjKind));
                        Prim := GrpIter.FirstPCBObject;
                        While (Prim <> Nil) And (Not Hit) Do
                        Begin
                            If RowsPcbLibDeleteKeeps(Prim, Kind, WantLayer, CF, CO, CV, CT, NConds,
                                FpName, XOrg, YOrg, LibBoard, HasBounds, BL, BB, BR, BT) Then Hit := True
                            Else Prim := GrpIter.NextPCBObject;
                        End;
                        { removed while the iterator is open: closing it first  }
                        { releases the object it handed out                    }
                        If Hit And (Prim <> Nil) Then
                        Begin
                            Try
                                Target.RemovePCBObject(Prim);
                                PCBServer.DestroyPCBObject(Prim);
                            Except
                                Hit := False;
                            End;
                        End;
                    Finally
                        Target.GroupIterator_Destroy(GrpIter);
                    End;
                    Go := Hit;
                End;
            Finally
                PcbEndEdit(0);
            End;
            Remain := RowsPcbLibDeleteCount(Target, ObjKind, Kind, WantLayer, CF, CO, CV, CT,
                NConds, FpName, XOrg, YOrg, LibBoard,
                HasBounds, BL, BB, BR, BT);
        Finally
            If WasCurrent Then
            Begin
                PcbLib.SetState_CurrentComponent(Target);
                If TempMade Then
                Begin
                    PcbLib.RemoveComponent(Holder);
                    PcbLib.DeRegisterComponent(Holder);
                    PCBServer.DestroyPCBLibComp(Holder);
                End;
            End;
        End;
        If Before > Remain Then
        Begin
            Try LibBoard.ViewManager_FullUpdate; Except End;
            MarkDocDirtyByPath(UsedPath);
        End;
        RowsProfMark('remove');
        Result := BuildSuccessResponse(RequestId,
            '{"doc":"pcblib","kind":"' + Kind + '"'
            + ',"footprint":"' + EscapeJsonString(FpName) + '"'
            + ',"matched":' + IntToStr(Before)
            + ',"removed":' + IntToStr(Before - Remain)
            + ',"left":' + IntToStr(Remain)
            + ',"route":"footprint off screen"'
            + RowsProfJson(0) + '}');
    Finally
        If Conds <> Nil Then Conds.Free;
        If CF <> Nil Then CF.Free;
        If CO <> Nil Then CO.Free;
        If CV <> Nil Then CV.Free;
        If CT <> Nil Then CT.Free;
    End;
End;

{..............................................................................}
{ rows.create_rows / rows.delete_rows doc=pcb kind=track|arc|text              }
{                                                                              }
{ FREE objects of the board in front. Create: one new object a row (layer is  }
{ required; net names a net the board has), every layer and net checked       }
{ before the first object, each object added to the board with its           }
{ registration. Delete: the read's scope (net, layer, bounds) and conditions, }
{ FREE objects only -- never a part's or a pour's -- and never everything     }
{ unless all=true; collected first, then removed, as the generic delete does. }
{..............................................................................}

{ The board table as a create sees it: the net may be given. }
Function RowsPcbCreateSpec(Kind : String) : String;
Begin
    Result := StringReplace(RowsPcbSpec(Kind), '|net:s:r', '|net:s:w', -1);
End;

Function RowsPcbCreate(Kind : String; Params : String; RequestId : String) : String;
Var
    Spec, Problem, Code, Path, Notes, Key, V, LayerCache, IdsJ, Addr : String;
    Board : IPCB_Board;
    Obj : IPCB_Primitive;
    Iterator : IPCB_BoardIterator;
    Net : IPCB_Net;
    Nets : TInterfaceList;
    NetNames, Ids, Texts, RS, RE, Keys, Vals, Types : TStringList;
    K, S, E, F, NRows, Created, Failed, ObjType, NetAt : Integer;
    WriteLayer : TLayer;
    Ok, HasLayer, WantNets : Boolean;
Begin
    ObjType := RowsPcbObjType(Kind);
    Spec := RowsPcbCreateSpec(Kind);
    Ids := TStringList.Create;
    Texts := TStringList.Create;
    RS := TStringList.Create;
    RE := TStringList.Create;
    Keys := TStringList.Create;
    Vals := TStringList.Create;
    Types := TStringList.Create;
    NetNames := TStringList.Create;
    Nets := TInterfaceList.Create;
    Try
        Problem := RowsTakeRows(Spec, Params, '',
            Ids, Texts, RS, RE, Keys, Vals, Types, Code);
        If Problem <> '' Then
        Begin
            Result := BuildErrorResponse(RequestId, Code, Problem);
            Exit;
        End;
        NRows := Ids.Count;
        Board := RowsFocusedBoard(Path, Problem);
        If Board = Nil Then
        Begin
            Result := BuildErrorResponse(RequestId, 'NO_PCB', Problem);
            Exit;
        End;
        WantNets := Keys.IndexOf('net') >= 0;
        If WantNets Then
        Begin
            Iterator := Board.BoardIterator_Create;
            Try
                Iterator.AddFilter_ObjectSet(MkSet(eNetObject));
                Iterator.AddFilter_IPCB_LayerSet(LayerSet.AllLayers);
                Iterator.AddFilter_Method(eProcessAll);
                Net := Iterator.FirstPCBObject;
                While Net <> Nil Do
                Begin
                    V := '';
                    Try V := Net.Name; Except End;
                    NetNames.Add(UpperCase(V));
                    Nets.Add(Net);
                    Net := Iterator.NextPCBObject;
                End;
            Finally
                Board.BoardIterator_Destroy(Iterator);
            End;
        End;

        { every layer and net, before the first object }
        Notes := '';
        LayerCache := '';
        For K := 0 To NRows - 1 Do
        Begin
            S := StrToInt(RS.Strings[K]);
            E := StrToInt(RE.Strings[K]);
            HasLayer := False;
            For F := S To E - 1 Do
            Begin
                Key := Keys.Strings[F];
                V := Vals.Strings[F];
                If Key = 'layer' Then
                Begin
                    HasLayer := True;
                    If ResolveLayerIdCached(Board, V, LayerCache) = eNoLayer Then
                        Notes := Notes + 'row ' + Ids.Strings[K] + ': no layer named "' + V + '";';
                End
                Else If (Key = 'net') And (Trim(V) <> '') Then
                    If NetNames.IndexOf(UpperCase(Trim(V))) < 0 Then
                        Notes := Notes + 'row ' + Ids.Strings[K] + ': no net named "' + V + '";';
            End;
            If Not HasLayer Then
                Notes := Notes + 'row ' + Ids.Strings[K] + ': a new ' + Kind + ' needs layer=;';
            If Kind = 'region' Then
            Begin
                V := RowsFlatValue(Keys, Vals, S, E, 'outline');
                If V = '' Then
                    Notes := Notes + 'row ' + Ids.Strings[K] + ': a new region needs outline=;'
                Else If Not RowsOutlineOk(V) Then
                    Notes := Notes + 'row ' + Ids.Strings[K] + ': outline is not three or more vertices x,y or x,y,sweep;';
            End;
        End;
        If Notes <> '' Then
        Begin
            Result := BuildErrorResponse(RequestId, 'ROWS_REFUSED',
                Notes + ' nothing was created');
            Exit;
        End;
        RowsProfMark('find');

        Created := 0;
        Failed := 0;
        IdsJ := '';
        PcbBeginEdit(0);
        Try
            For K := 0 To NRows - 1 Do
            Begin
                S := StrToInt(RS.Strings[K]);
                E := StrToInt(RE.Strings[K]);
                Ok := True;
                Addr := '-';
                Try
                    Obj := PCBServer.PCBObjectFactory(ObjType, eNoDimension, eCreate_Default);
                    For F := S To E - 1 Do
                        If RowsFlatWrites(Keys, F) Then
                        Begin
                            Key := Keys.Strings[F];
                            V := Vals.Strings[F];
                            If Key = 'net' Then
                            Begin
                                If Trim(V) <> '' Then
                                Begin
                                    NetAt := NetNames.IndexOf(UpperCase(Trim(V)));
                                    Net := Nets.Items[NetAt];
                                    Obj.Net := Net;
                                End;
                            End
                            Else
                            Begin
                                WriteLayer := eNoLayer;
                                If Key = 'layer' Then
                                    WriteLayer := ResolveLayerIdCached(Board, V, LayerCache);
                                If Not RowsPcbSet(Obj, Kind, Key, V, 'coord', WriteLayer) Then
                                Begin
                                    Ok := False;
                                    Notes := Notes + 'row ' + Ids.Strings[K] + ': ' + Key
                                        + ' was not written;';
                                End;
                            End;
                        End;
                    Board.AddPCBObject(Obj);
                    PCBServer.SendMessageToRobots(Board.I_ObjectAddress, c_Broadcast,
                        PCBM_BoardRegisteration, Obj.I_ObjectAddress);
                    Addr := IntToStr(Obj.I_ObjectAddress);
                Except
                    Ok := False;
                    Notes := Notes + 'row ' + Ids.Strings[K] + ': raised;';
                End;
                If Ok Then Inc(Created) Else Inc(Failed);
                IdsJ := IdsJ + ',"' + Addr + '"';
            End;
        Finally
            PcbEndEdit(0);
        End;
        RowsProfMark('create');
        Try Board.ViewManager_FullUpdate; Except End;
        MarkDocDirtyByPath(Board.FileName);
        RowsProfMark('settle');

        Result := BuildSuccessResponse(RequestId,
            '{"doc":"pcb","kind":"' + Kind + '"'
            + ',"rows":' + IntToStr(NRows)
            + ',"created":' + IntToStr(Created)
            + ',"failed":' + IntToStr(Failed)
            + ',"results":[]'
            + ',"ids":[' + Copy(IdsJ, 2, Length(IdsJ)) + ']'
            + ',"note":"' + EscapeJsonString(Notes) + '"'
            + RowsProfJson(0) + '}');
    Finally
        Ids.Free;  Texts.Free;  NetNames.Free;
        RS.Free;  RE.Free;  Keys.Free;  Vals.Free;  Types.Free;
    End;
End;

Function RowsPcbDelete(Kind : String; Params : String; RequestId : String) : String;
Var
    Spec, Problem, Code, Path, Route, NetWant, OwnerWant, PouredWant, PatWant, Everything : String;
    Board : IPCB_Board;
    Obj : IPCB_Primitive;
    Conds, CF, CO, CV, CT, Desigs, Fields, Types, Lines, Ids, Hits, FoundK : TStringList;
    Found, Again : TInterfaceList;
    LayerId : TLayer;
    HasLayer, HasBounds, More : Boolean;
    BL, BB, BR, BT, Matched, Scanned, Repeats, Before, Remain, J : Integer;
Begin
    Spec := RowsPcbSpec(Kind);
    Everything := LowerCase(Trim(ExtractJsonValue(Params, 'all')));
    Conds := Nil;
    CF := Nil;  CO := Nil;  CV := Nil;  CT := Nil;
    Desigs := TStringList.Create;
    Desigs.Sorted := True;
    Fields := TStringList.Create;
    Types := TStringList.Create;
    Lines := TStringList.Create;
    Ids := TStringList.Create;
    Hits := TStringList.Create;
    FoundK := TStringList.Create;
    Found := TInterfaceList.Create;
    Again := TInterfaceList.Create;
    Try
        Conds := RowsCompileWhere(Spec, ExtractJsonValue(Params, 'where'), Problem);
        If Problem <> '' Then
        Begin
            Result := BuildErrorResponse(RequestId, 'BAD_WHERE',
                Problem + '; nothing was removed');
            Exit;
        End;
        CF := RowsColumn(Conds, 0);
        CO := RowsColumn(Conds, 1);
        CV := RowsColumn(Conds, 2);
        CT := RowsColumn(Conds, 3);
        Board := RowsFocusedBoard(Path, Problem);
        If Board = Nil Then
        Begin
            Result := BuildErrorResponse(RequestId, 'NO_PCB', Problem);
            Exit;
        End;
        Problem := RowsPcbScope(Params, Board, 'coord', NetWant, OwnerWant, PouredWant, PatWant,
            Desigs, HasLayer, LayerId, HasBounds, BL, BB, BR, BT, Code);
        If Problem <> '' Then
        Begin
            Result := BuildErrorResponse(RequestId, Code, Problem + '; nothing was removed');
            Exit;
        End;
        { free objects only: a part's and a pour's are theirs }
        OwnerWant := 'free';
        PouredWant := 'exclude';
        PatWant := '';
        Desigs.Text := '';
        If (Conds.Count = 0) And (NetWant = '') And (Not HasLayer) And (Not HasBounds)
            And (Everything <> 'true') Then
        Begin
            Result := BuildErrorResponse(RequestId, 'MISSING_PARAMS',
                'give where=, or a net / layer / bounds scope, or all=true for every free '
                + Kind + ' of the board; nothing was removed');
            Exit;
        End;
        RowsProfMark('open');
        Matched := 0;  Scanned := 0;  Repeats := 0;  More := False;
        Route := RowsPcbWalk(Board, Fields, Kind, 'collect', 'coord', NetWant, HasLayer, LayerId,
            OwnerWant, PouredWant, Desigs, PatWant, HasBounds, BL, BB, BR, BT, Fields, Types,
            CF, CO, CV, CT, Lines, 0, 0, Matched, More, Ids, Hits, Found, FoundK,
            Repeats, Scanned);
        Before := Found.Count;
        RowsProfMark('find');
        Remain := Before;
        If Before > 0 Then
        Begin
            PcbBeginEdit(0);
            Try
                For J := 0 To Found.Count - 1 Do
                Begin
                    Obj := Found.Items[J];
                    Try
                        PCBServer.SendMessageToRobots(Board.I_ObjectAddress, c_Broadcast,
                            PCBM_BoardRegisteration, Obj.I_ObjectAddress);
                        Board.RemovePCBObject(Obj);
                    Except
                        { not lost: the fresh walk after the edit counts what stayed }
                    End;
                End;
            Finally
                PcbEndEdit(0);
            End;
            Matched := 0;  Scanned := 0;  Repeats := 0;  More := False;
            RowsPcbWalk(Board, Fields, Kind, 'collect', 'coord', NetWant, HasLayer, LayerId,
                OwnerWant, PouredWant, Desigs, PatWant, HasBounds, BL, BB, BR, BT, Fields, Types,
                CF, CO, CV, CT, Lines, 0, 0, Matched, More, Ids, Hits, Again, FoundK,
                Repeats, Scanned);
            Remain := Again.Count;
            Try Board.ViewManager_FullUpdate; Except End;
            MarkDocDirtyByPath(Board.FileName);
        End;
        RowsProfMark('remove');
        Result := BuildSuccessResponse(RequestId,
            '{"doc":"pcb","kind":"' + Kind + '"'
            + ',"matched":' + IntToStr(Before)
            + ',"removed":' + IntToStr(Before - Remain)
            + ',"left":' + IntToStr(Remain)
            + ',"route":"' + Route + '"'
            + RowsProfJson(0) + '}');
    Finally
        If Conds <> Nil Then Conds.Free;
        If CF <> Nil Then CF.Free;
        If CO <> Nil Then CO.Free;
        If CV <> Nil Then CV.Free;
        If CT <> Nil Then CT.Free;
        Desigs.Free;  Fields.Free;  Types.Free;  Lines.Free;
        Ids.Free;  Hits.Free;  FoundK.Free;
    End;
End;

{ UnitStamp_RowsCreate - which build of RowsCreate.pas Altium compiled; 'dev' here. }
{ install-scripts writes the hash of this file into the deployed copy. }
Function UnitStamp_RowsCreate(Dummy : Integer) : String;
Begin
    Result := 'dev';
End;
