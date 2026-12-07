{ SPDX-License-Identifier: Apache-2.0                                   }
{ Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>       }
{ Copyright (c) 2026 Vincent Himpe <vincent.himpe@gmail.com>            }
{..............................................................................}
{ Rows.pas - the rows.* commands (docs/ROWS_CONTRACT.md): which kinds exist,   }
{ and the routing of a read or a write to its kind. Compiles after every      }
{ kind's unit (project/part: AnnotationMatrix.pas). A new kind adds one line  }
{ to each Case and to RowsKindsJson.                                          }
{..............................................................................}

{ One kinds entry: doc, kind, the container guard every written row needs,  }
{ the scope parameters that narrow its walk, the default unit, the fields.  }
Function RowsKindJson(Doc : String; Kind : String; Guard : String; Scope : String;
    Spec : String) : String;
Begin
    Result := '{"doc":"' + Doc + '","kind":"' + Kind + '"'
        + ',"container_guard":"' + Guard + '"'
        + ',"scope":[' + Scope + ']'
        + ',"units":"coord"'
        + ',"fields":' + RowsSpecJson(Spec) + '}';
End;

{ Every (doc, kind) built, with its field table. }
Function RowsKindsJson(Dummy : Integer) : String;
Var
    LibScope, BoardScope, CopperScope : String;
Begin
    LibScope := '"footprint","layer"';
    BoardScope := '"net","layer","designator","pattern","owner","bounds"';
    CopperScope := BoardScope + ',"poured"';
    Result := '{"kinds":['
        + RowsKindJson('pcblib', 'track', 'footprint', LibScope, RowsPcbLibTrackSpec(0))
        + ',' + RowsKindJson('pcblib', 'arc', 'footprint', LibScope, RowsPcbLibArcSpec(0))
        + ',' + RowsKindJson('pcblib', 'text', 'footprint', LibScope, RowsPcbLibTextSpec(0))
        + ',' + RowsKindJson('pcblib', 'region', 'footprint', LibScope, RowsPcbLibRegionSpec(0))
        + ',' + RowsKindJson('pcblib', 'fill', 'footprint', LibScope, RowsPcbLibFillSpec(0))
        + ',' + RowsKindJson('pcblib', 'via', 'footprint', LibScope, RowsPcbLibViaSpec(0))
        + ',' + RowsKindJson('pcblib', 'pad', 'footprint', LibScope, RowsPcbLibPadSpec(0))
        + ',' + RowsKindJson('pcb', 'track', '', CopperScope, RowsPcbTrackSpec(0))
        + ',' + RowsKindJson('pcb', 'arc', '', CopperScope, RowsPcbArcSpec(0))
        + ',' + RowsKindJson('pcb', 'region', '', CopperScope, RowsPcbRegionSpec(0))
        + ',' + RowsKindJson('pcb', 'via', '', BoardScope, RowsPcbViaSpec(0))
        + ',' + RowsKindJson('pcb', 'pad', '', BoardScope, RowsPcbPadSpec(0))
        + ',' + RowsKindJson('pcb', 'text', '', BoardScope, RowsPcbTextSpec(0))
        + ',' + RowsKindJson('pcb', 'part', '', BoardScope, RowsPcbPartSpec(0))
        + ',' + RowsKindJson('schlib', 'pin', 'symbol', '"symbol"', RowsSchLibPinSpec(0))
        + ',' + RowsKindJson('schlib', 'line', 'symbol', '"symbol"', RowsSchLibLineSpec(0))
        + ',' + RowsKindJson('schlib', 'polyline', 'symbol', '"symbol"', RowsSchLibPolylineSpec(0))
        + ',' + RowsKindJson('schlib', 'arc', 'symbol', '"symbol"', RowsSchLibArcSpec(0))
        + ',' + RowsKindJson('schlib', 'polygon', 'symbol', '"symbol"', RowsSGSpec('schlib', 'polygon'))
        + ',' + RowsKindJson('schlib', 'rectangle', 'symbol', '"symbol"', RowsSGSpec('schlib', 'rectangle'))
        + ',' + RowsKindJson('schlib', 'text', 'symbol', '"symbol"', RowsSGSpec('schlib', 'text'))
        + ',' + RowsKindJson('schlib', 'frame', 'symbol', '"symbol"', RowsSGSpec('schlib', 'frame'))
        + ',' + RowsKindJson('schlib', 'round_rectangle', 'symbol', '"symbol"', RowsSGSpec('schlib', 'round_rectangle'))
        + ',' + RowsKindJson('schlib', 'ellipse', 'symbol', '"symbol"', RowsSGSpec('schlib', 'ellipse'))
        + ',' + RowsKindJson('schlib', 'elliptical_arc', 'symbol', '"symbol"', RowsSGSpec('schlib', 'elliptical_arc'))
        + ',' + RowsKindJson('schlib', 'parameter', 'symbol', '"symbol"', RowsSGSpec('schlib', 'parameter'))
        + ',' + RowsKindJson('schlib', 'designator', 'symbol', '"symbol"', RowsSGSpec('schlib', 'designator'))
        + ',' + RowsKindJson('sch', 'line', '', '"document_path"', RowsSchLineSpec(0))
        + ',' + RowsKindJson('sch', 'polyline', '', '"document_path"', RowsSchPolylineSpec(0))
        + ',' + RowsKindJson('sch', 'arc', '', '"document_path"', RowsSchArcSpec(0))
        + ',' + RowsKindJson('sch', 'polygon', '', '"document_path"', RowsSGSpec('sch', 'polygon'))
        + ',' + RowsKindJson('sch', 'rectangle', '', '"document_path"', RowsSGSpec('sch', 'rectangle'))
        + ',' + RowsKindJson('sch', 'text', '', '"document_path"', RowsSGSpec('sch', 'text'))
        + ',' + RowsKindJson('sch', 'frame', '', '"document_path"', RowsSGSpec('sch', 'frame'))
        + ',' + RowsKindJson('sch', 'round_rectangle', '', '"document_path"', RowsSGSpec('sch', 'round_rectangle'))
        + ',' + RowsKindJson('sch', 'ellipse', '', '"document_path"', RowsSGSpec('sch', 'ellipse'))
        + ',' + RowsKindJson('sch', 'elliptical_arc', '', '"document_path"', RowsSGSpec('sch', 'elliptical_arc'))
        + ',' + RowsKindJson('project', 'part', '', '"document_path","sheet","compile"',
            RowsPrjPartSpec(0))
        + ']}';
End;

{ The refusal for a doc / kind pair that is not built. }
Function RowsBadKind(RequestId : String; Doc : String; Kind : String) : String;
Begin
    Result := BuildErrorResponse(RequestId, 'BAD_KIND',
        'No rows kind "' + Kind + '" for doc "' + Doc + '". Built: pcblib/track, '
        + 'pcblib/arc, pcblib/text, pcblib/region, pcblib/fill (read only), pcblib/via, pcblib/pad, pcb/track, pcb/arc, '
        + 'pcb/region, pcb/via, pcb/pad, pcb/text, pcb/part, schlib/pin, and line, polyline, arc, polygon, rectangle, '
        + 'text, frame, round_rectangle, ellipse, elliptical_arc for schlib and sch, schlib/parameter, '
        + 'schlib/designator, project/part. rows.list_kinds lists them with their fields.');
End;

Function HandleRowsCommand(Action : String; Params : String; RequestId : String) : String;
Var
    Doc, Kind, Key, Undo, Verify : String;
Begin
    RowsProfStart(Params);
    If Action = 'list_kinds' Then
    Begin
        Result := BuildSuccessResponse(RequestId, RowsKindsJson(0));
        Exit;
    End;
    Doc := LowerCase(Trim(ExtractJsonValue(Params, 'doc')));
    Kind := LowerCase(Trim(ExtractJsonValue(Params, 'kind')));
    If (Doc = '') Or (Kind = '') Then
    Begin
        Result := BuildErrorResponse(RequestId, 'MISSING_PARAMS',
            'doc (pcblib, pcb, schlib, sch, project) and kind are required');
        Exit;
    End;
    Key := Doc + '/' + Kind;
    If Action = 'read_rows' Then
    Begin
        Case Key Of
            'pcblib/track': Result := RowsPcbLibTrackRead(Params, RequestId);
            'pcblib/arc':   Result := RowsPcbLibArcRead(Params, RequestId);
            'pcblib/text':  Result := RowsPcbLibTextRead(Params, RequestId);
            'pcblib/region': Result := RowsPcbLibMoreRead(Params, RequestId, 'region');
            'pcblib/fill':  Result := RowsPcbLibMoreRead(Params, RequestId, 'fill');
            'pcb/region':   Result := RowsPcbRead('region', Params, RequestId);
            'pcblib/via':   Result := RowsPcbLibViaRead(Params, RequestId);
            'pcblib/pad':   Result := RowsPcbLibPadRead(Params, RequestId);
            'pcb/track':    Result := RowsPcbTrackRead(Params, RequestId);
            'pcb/arc':      Result := RowsPcbArcRead(Params, RequestId);
            'pcb/via':      Result := RowsPcbViaRead(Params, RequestId);
            'pcb/pad':      Result := RowsPcbPadRead(Params, RequestId);
            'pcb/text':     Result := RowsPcbRead('text', Params, RequestId);
            'pcb/part':     Result := RowsPcbRead('part', Params, RequestId);
            'schlib/pin':   Result := RowsSchLibPinRead(Params, RequestId);
            'schlib/line', 'schlib/polyline', 'schlib/arc', 'sch/line', 'sch/polyline',
            'sch/arc', 'schlib/polygon', 'schlib/rectangle', 'schlib/text', 'sch/polygon',
            'sch/rectangle', 'sch/text', 'schlib/frame', 'sch/frame',
            'schlib/round_rectangle', 'schlib/ellipse', 'schlib/elliptical_arc',
            'sch/round_rectangle', 'sch/ellipse', 'sch/elliptical_arc',
            'schlib/parameter', 'schlib/designator':
                            Result := RowsSGRead(Doc, Kind, Params, RequestId);
            'project/part': Result := RowsPrjPartRead(Params, RequestId);
        Else
            Result := RowsBadKind(RequestId, Doc, Kind);
        End;
    End
    Else If Action = 'write_rows' Then
    Begin
        Undo := LowerCase(Trim(ExtractJsonValue(Params, 'undo')));
        If (Undo <> '') And (Undo <> 'true') And (Undo <> 'false') Then
        Begin
            Result := BuildErrorResponse(RequestId, 'BAD_PARAM',
                'undo must be true or false, not ' + Undo + '; nothing was changed');
            Exit;
        End;
        { undo=false and verify=false: the PCB library and board writers. A }
        { schematic object's modify bracket is also what redraws it.        }
        If (Undo = 'false') And (Doc <> 'pcblib') And (Doc <> 'pcb') Then
        Begin
            Result := BuildErrorResponse(RequestId, 'BAD_PARAM',
                'undo=false is for pcblib and pcb writes only, not ' + Key
                + '; nothing was changed');
            Exit;
        End;
        Verify := LowerCase(Trim(ExtractJsonValue(Params, 'verify')));
        If (Verify <> '') And (Verify <> 'true') And (Verify <> 'false') Then
        Begin
            Result := BuildErrorResponse(RequestId, 'BAD_PARAM',
                'verify must be true or false, not ' + Verify + '; nothing was changed');
            Exit;
        End;
        If (Verify = 'false') And (Doc <> 'pcblib') And (Doc <> 'pcb') Then
        Begin
            Result := BuildErrorResponse(RequestId, 'BAD_PARAM',
                'verify=false is for pcblib and pcb writes only, not ' + Key
                + '; nothing was changed');
            Exit;
        End;
        Case Key Of
            'pcblib/track': Result := RowsPcbLibTrackWrite(Params, RequestId);
            'pcblib/arc':   Result := RowsPcbLibArcWrite(Params, RequestId);
            'pcblib/text':  Result := RowsPcbLibTextWrite(Params, RequestId);
            'pcblib/region': Result := RowsPcbLibMoreWrite(Params, RequestId, 'region');
            'pcb/region':   Result := RowsPcbWrite('region', Params, RequestId);
            'pcblib/via':   Result := RowsPcbLibViaWrite(Params, RequestId);
            'pcblib/pad':   Result := RowsPcbLibPadWrite(Params, RequestId);
            'pcb/track':    Result := RowsPcbTrackWrite(Params, RequestId);
            'pcb/arc':      Result := RowsPcbArcWrite(Params, RequestId);
            'pcb/via':      Result := RowsPcbViaWrite(Params, RequestId);
            'pcb/pad':      Result := RowsPcbPadWrite(Params, RequestId);
            'pcb/text':     Result := RowsPcbWrite('text', Params, RequestId);
            'pcb/part':     Result := RowsPcbWrite('part', Params, RequestId);
            'schlib/pin':   Result := RowsSchLibPinWrite(Params, RequestId);
            'schlib/line', 'schlib/polyline', 'schlib/arc', 'sch/line', 'sch/polyline',
            'sch/arc', 'schlib/polygon', 'schlib/rectangle', 'schlib/text', 'sch/polygon',
            'sch/rectangle', 'sch/text', 'schlib/frame', 'sch/frame',
            'schlib/round_rectangle', 'schlib/ellipse', 'schlib/elliptical_arc',
            'sch/round_rectangle', 'sch/ellipse', 'sch/elliptical_arc',
            'schlib/parameter', 'schlib/designator':
                            Result := RowsSGWrite(Doc, Kind, Params, RequestId);
            'project/part': Result := RowsPrjPartWrite(Params, RequestId);
        Else
            Result := RowsBadKind(RequestId, Doc, Kind);
        End;
    End
    Else If Action = 'create_rows' Then
    Begin
        If (Key = 'pcblib/pad') Or (Key = 'pcblib/via') Or (Key = 'pcblib/track')
            Or (Key = 'pcblib/arc') Or (Key = 'pcblib/text') Or (Key = 'pcblib/region') Then
            Result := RowsPcbLibCreate(Kind, Params, RequestId)
        Else If (Key = 'pcb/track') Or (Key = 'pcb/arc') Or (Key = 'pcb/text')
            Or (Key = 'pcb/region') Then
            Result := RowsPcbCreate(Kind, Params, RequestId)
        Else If Key = 'schlib/pin' Then
            Result := RowsSchLibPinCreate(Params, RequestId)
        Else If ((Doc = 'sch') Or (Doc = 'schlib')) And (RowsSGObjectId(Kind) <> 0) Then
            Result := RowsSGCreate(Doc, Kind, Params, RequestId)
        Else
            Result := BuildErrorResponse(RequestId, 'BAD_KIND',
                'rows.create_rows is built for pcblib pad, via, track, arc, text, region; pcb '
                + 'track, arc, text, region; schlib/pin and the sch and schlib drawing kinds, not ' + Key
                + '; nothing was created');
    End
    Else If Action = 'delete_rows' Then
    Begin
        If Key = 'schlib/pin' Then
            Result := RowsSchLibPinDelete(Params, RequestId)
        Else If (Key = 'pcblib/track') Or (Key = 'pcblib/arc') Or (Key = 'pcblib/text')
            Or (Key = 'pcblib/region') Or (Key = 'pcblib/fill') Then
            Result := RowsPcbLibDelete(Kind, Params, RequestId)
        Else If (Key = 'pcb/track') Or (Key = 'pcb/arc') Or (Key = 'pcb/text')
            Or (Key = 'pcb/region') Then
            Result := RowsPcbDelete(Kind, Params, RequestId)
        Else If ((Doc = 'sch') Or (Doc = 'schlib')) And (RowsSGObjectId(Kind) <> 0) Then
            Result := RowsSGDelete(Doc, Kind, Params, RequestId)
        Else
            Result := BuildErrorResponse(RequestId, 'BAD_KIND',
                'rows.delete_rows is built for pcblib and pcb track, arc, text, region; pcblib/fill; schlib/pin '
                + 'and the sch and schlib drawing kinds, not ' + Key + '; nothing was removed');
    End
    Else
        Result := BuildErrorResponse(RequestId, 'UNKNOWN_ACTION',
            'Unknown rows action: ' + Action + '. Use rows.list_kinds, rows.read_rows, rows.write_rows, rows.create_rows or rows.delete_rows.');
End;

{ UnitStamp_Rows - which build of Rows.pas Altium compiled; 'dev' here. }
{ install-scripts writes the hash of this file into the deployed copy. }
Function UnitStamp_Rows(Dummy : Integer) : String;
Begin
    Result := 'dev';
End;
