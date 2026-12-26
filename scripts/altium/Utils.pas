{ SPDX-License-Identifier: Apache-2.0                                   }
{ Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>                                      }
{..............................................................................}
{ Utils.pas - Utility functions for the Altium integration bridge                             }
{..............................................................................}

Function MilsToCoord(Mils : Integer) : TCoord;
Begin
    Result := Mils * 10000; // 1 mil = 10000 internal units
End;

Function CoordToMils(Coord : TCoord) : Integer;
Begin
    Result := Round(Coord / 10000);
End;

{ sub-mil coordinates: local patch 2026-09-18 }
Function MilsToCoordF(Mils : Double) : TCoord;
Begin
    Result := Round(Mils * 10000);  // 1 mil = 10000 internal units, keeps 1e-4 mil
End;

Function CoordToMilsF(Coord : TCoord) : Double;
Begin
    Result := Coord / 10000;
End;

Function MMToCoord(MM : Double) : TCoord;
Begin
    Result := Round(MM * 10000000 / 25.4);
End;

Function CoordToMM(Coord : TCoord) : Double;
Begin
    Result := Coord * 25.4 / 10000000;
End;

{ Altium's version as major * 100 + minor (22.8 is 2208), 0 when it cannot  }
{ be read.                                                                  }
Function AltiumVersionCode(Dummy : Integer) : Integer;
Var
    Ver, Rest : String;
    Major, Minor : Integer;
Begin
    Ver := '';
    Try Ver := Client.GetProductVersion; Except Ver := ''; End;
    Result := 0;
    If Pos('.', Ver) < 2 Then Exit;
    Major := StrToIntDef(Copy(Ver, 1, Pos('.', Ver) - 1), 0);
    Rest := Copy(Ver, Pos('.', Ver) + 1, Length(Ver));
    If Pos('.', Rest) > 0 Then Rest := Copy(Rest, 1, Pos('.', Rest) - 1);
    Minor := StrToIntDef(Rest, 0);
    Result := Major * 100 + Minor;
End;

{ Custom pad shapes arrived in Altium Designer 22.8 (release notes, August  }
{ 2022). Before that eCustomShape is an undeclared identifier: on AD 21.4   }
{ a pad read that reached it stopped the polling loop with an error box no  }
{ Try catches. So the version is read first, in an If of its own.           }
Function PadCustomShapeSupported(Dummy : Integer) : Boolean;
Begin
    Result := AltiumVersionCode(0) >= 2208;
End;

{ True when a pad shape is a custom shape. Every pad reader asks this, not  }
{ eCustomShape itself: where custom shapes are missing no pad has one.      }
Function ShapeIsCustom(S : Integer) : Boolean;
Begin
    Result := False;
    If Not PadCustomShapeSupported(0) Then Exit;
    Result := S = eCustomShape;
End;

{ Lengths in the caller's unit: 'mil' (also empty, the default) or 'mm'.    }
{ Authoring took whole mils only, so 1.625 mm arrived as 64 mil and read    }
{ back as 1.6256 mm, off a metric grid on every pad. The mil path is        }
{ MilsToCoordF, which equals MilsToCoord for whole mils, so a caller that   }
{ never passes units places exactly what it did before.                     }
Function UnitsAreMM(Units : String) : Boolean;
Begin
    Result := LowerCase(Trim(Units)) = 'mm';
End;

{ '' when the unit is one of the two, else the refusal to send.             }
Function UnitsProblem(Units : String) : String;
Var
    U : String;
Begin
    Result := '';
    U := LowerCase(Trim(Units));
    If (U <> '') And (U <> 'mil') And (U <> 'mils') And (U <> 'mm') Then
        Result := 'Unknown units: ' + Units + '. Use mil or mm.';
End;

Function CoordFromUnits(Value : Double; Units : String) : TCoord;
Begin
    If UnitsAreMM(Units) Then Result := MMToCoord(Value)
    Else Result := MilsToCoordF(Value);
End;

{ The other way: a coordinate in the caller's unit, for a read-back. }
Function CoordToUnits(Coord : TCoord; Units : String) : Double;
Begin
    If UnitsAreMM(Units) Then Result := CoordToMilsF(Coord) * 0.0254
    Else Result := CoordToMilsF(Coord);
End;

{ A default written in mils, in the caller's unit. A bare default of 60 is  }
{ 60 mils; read as millimetres it would be a 60 mm pad.                     }
Function MilsInUnits(Mils : Double; Units : String) : Double;
Begin
    If UnitsAreMM(Units) Then Result := Mils * 0.0254
    Else Result := Mils;
End;

{..............................................................................}
{ ResolveSchLibForLoad - any library path in, a loadable .SchLib path out.     }
{                                                                              }
{ NEVER HAND AN .IntLib TO ALTIUM FROM THIS BRIDGE. CreateLibCompInfoReader    }
{ and LoadComponentFromLibrary both accept the path and then raise the         }
{ "Open Integrated Library" modal, which no Try/Except can catch and which     }
{ wedges the polling loop. Reported from the field 2026-09-21 as a repeating   }
{ dialog storm that had to be cleared with "Apply to all libraries" before     }
{ the bridge answered again.                                                   }
{                                                                              }
{ THE ROUND TRIP IS WHY THIS KEEPS HAPPENING, and it is not caller error. A    }
{ PLACED component records its source library as the .IntLib, so every path    }
{ that READS a design (plan_from_sheet, component metadata) reports .IntLib,   }
{ and every path that WRITES one needs .SchLib. Reading produced exactly what  }
{ writing rejected, and the only symptom was LOAD_FAILED.                      }
{                                                                              }
{ The two candidate locations are the ones Lib_ExtractIntLib already probes    }
{ after running IntegratedLibrary:ExtractSources: a sibling folder named after }
{ the IntLib, then beside the IntLib itself. Both are checked with FileExists  }
{ rather than handed to Altium, so an unresolvable path costs a disk stat and  }
{ not a modal.                                                                 }
{                                                                              }
{ Returns '' when nothing usable exists, with Reason saying what was tried.    }
{..............................................................................}

Function ResolveSchLibForLoad(LibPath : String; Var Reason : String) : String;
Var
    Ext, BaseName, ParentDir, GrandDir, Candidate, Tried : String;
Begin
    Result := '';
    Reason := '';
    If LibPath = '' Then
    Begin
        Reason := 'no library path given';
        Exit;
    End;

    Ext := UpperCase(ExtractFileExt(LibPath));

    If Ext = '.SCHLIB' Then
    Begin
        If FileExists(LibPath) Then Result := LibPath
        Else Reason := 'no such .SchLib on disk: ' + LibPath;
        Exit;
    End;

    If Ext = '.INTLIB' Then
    Begin
        BaseName := ChangeFileExt(ExtractFileName(LibPath), '');
        ParentDir := ExtractFilePath(LibPath);

        Candidate := ParentDir + BaseName + '\' + BaseName + '.SchLib';
        Tried := Candidate;
        If FileExists(Candidate) Then
        Begin
            Result := Candidate;
            Exit;
        End;

        Candidate := ParentDir + BaseName + '.SchLib';
        Tried := Tried + ' and ' + Candidate;
        If FileExists(Candidate) Then
        Begin
            Result := Candidate;
            Exit;
        End;

        { THE LIBRARY-PACKAGE LAYOUT, which is what real libraries use and   }
        { what the first two candidates miss. A .LibPkg compiles its .IntLib }
        { into "Project Outputs for <Base>\", so the source .SchLib sits one }
        { level UP from the .IntLib, beside the .LibPkg:                     }
        {                                                                     }
        {   <Base>\<Base>.SchLib                     <- source           }
        {   <Base>\Project Outputs for <Base>\<Base>.IntLib <- compiled   }
        {                                                                     }
        { MEASURED 2026-09-21 against a real library package:                  }
        { neither of the candidates above exists for them, only this one.     }
        { Walking up by name rather than matching the folder's title keeps    }
        { this working when the output folder is renamed or localised.        }
        { Trimmed by hand: ExcludeTrailingBackslash is NOT declared in    }
        { DelphiScript, and calling an undeclared identifier raises the    }
        { modal this whole resolver exists to avoid. Copy/Length/          }
        { ExtractFilePath are all attested in this codebase.               }
        GrandDir := ParentDir;
        If Length(GrandDir) > 0 Then
            If Copy(GrandDir, Length(GrandDir), 1) = '\' Then
                GrandDir := Copy(GrandDir, 1, Length(GrandDir) - 1);
        GrandDir := ExtractFilePath(GrandDir);
        If GrandDir <> '' Then
        Begin
            Candidate := GrandDir + BaseName + '.SchLib';
            Tried := Tried + ' and ' + Candidate;
            If FileExists(Candidate) Then
            Begin
                Result := Candidate;
                Exit;
            End;
        End;

        Reason := 'an .IntLib cannot be loaded directly and no extracted '
            + '.SchLib was found. Looked in ' + Tried
            + '. Run lib_extract_intlib on ' + LibPath + ' first.';
        Exit;
    End;

    { No extension, or something else: only a bare name is worth a guess, and }
    { only as a .SchLib. A bare name is NOT resolved against the library      }
    { search path here on purpose, because that is the lookup that silently   }
    { returns a reader for a different library.                               }
    If Ext = '' Then
    Begin
        Candidate := LibPath + '.SchLib';
        If FileExists(Candidate) Then
        Begin
            Result := Candidate;
            Exit;
        End;
        Reason := 'library path has no extension and ' + Candidate
            + ' does not exist; pass the full path to the .SchLib';
        Exit;
    End;

    Reason := 'unsupported library type "' + Ext + '"; pass a .SchLib path';
End;

{ SafeSchLibPath - a library path that is safe to hand to Altium.              }
{                                                                              }
{ Wraps ResolveSchLibForLoad for the call sites that already handle a Nil      }
{ reader and want no new error handling. An .IntLib that cannot be resolved    }
{ comes back as '' rather than being passed through, because passing it is     }
{ precisely what raises the modal; the caller's existing "reader is Nil" arm   }
{ then reports an ordinary error. Anything else that fails to resolve is       }
{ returned unchanged, so this cannot turn a call that works today into a       }
{ failure.                                                                     }
Function SafeSchLibPath(LibPath : String) : String;
Var
    Resolved, Reason : String;
Begin
    Resolved := ResolveSchLibForLoad(LibPath, Reason);
    If Resolved <> '' Then
    Begin
        Result := Resolved;
        Exit;
    End;
    If UpperCase(ExtractFileExt(LibPath)) = '.INTLIB' Then Result := ''
    Else Result := LibPath;
End;

Function CoordWithinTol(A, B, Tol : Integer) : Boolean;
Begin
    Result := Abs(A - B) <= Tol;
End;

{ True if (X,Y) is within Tol of the segment (X1,Y1)-(X2,Y2). Orthogonal }
{ schematic wires (the common case) are exact. Diagonal segments use a   }
{ bounding-box test so we never need a 64-bit multiply.                  }
Function PointNearSegment(X, Y, X1, Y1, X2, Y2, Tol : Integer) : Boolean;
Var
    Lo, Hi : Integer;
Begin
    Result := False;
    If (X1 = X2) And (Y1 = Y2) Then
    Begin
        Result := CoordWithinTol(X, X1, Tol) And CoordWithinTol(Y, Y1, Tol);
        Exit;
    End;
    If X1 = X2 Then
    Begin
        If Not CoordWithinTol(X, X1, Tol) Then Exit;
        Lo := Y1;
        If Y2 < Lo Then Lo := Y2;
        Hi := Y1;
        If Y2 > Hi Then Hi := Y2;
        Result := (Y >= Lo - Tol) And (Y <= Hi + Tol);
        Exit;
    End;
    If Y1 = Y2 Then
    Begin
        If Not CoordWithinTol(Y, Y1, Tol) Then Exit;
        Lo := X1;
        If X2 < Lo Then Lo := X2;
        Hi := X1;
        If X2 > Hi Then Hi := X2;
        Result := (X >= Lo - Tol) And (X <= Hi + Tol);
        Exit;
    End;
    Lo := X1;
    If X2 < Lo Then Lo := X2;
    Hi := X1;
    If X2 > Hi Then Hi := X2;
    If (X < Lo - Tol) Or (X > Hi + Tol) Then Exit;
    Lo := Y1;
    If Y2 < Lo Then Lo := Y2;
    Hi := Y1;
    If Y2 > Hi Then Hi := Y2;
    Result := (Y >= Lo - Tol) And (Y <= Hi + Tol);
End;

{ Some Altium members hand back True as the number 1, which an If takes for }
{ False; unlike False it still is.                                          }
Function BoolToJsonStr(Value : Boolean) : String;
Begin
    If Value <> False Then Result := 'true'
    Else Result := 'false';
End;

{ The first condition in a filter that is not Name=Value, or '' when every }
{ one is. A filter is Name=Value pairs joined by |, nothing else. A bare     }
{ name (IsDesignator) or an Altium query (OnLayer('TopLayer') Or ...) used   }
{ to be skipped, which emptied the filter and matched every object: an       }
{ obj_delete given one removed every track on the board and reported         }
{ success. Names are letters, digits, '_' and '.' (Designator.Text).        }
{ FilterOpPos - where a condition's operator starts (its first = ! < > or }
{ ~), 0 when it has none. Names hold none of those characters.            }
Function FilterOpPos(Condition : String) : Integer;
Var
    I : Integer;
Begin
    Result := 0;
    For I := 1 To Length(Condition) Do
        If Pos(Copy(Condition, I, 1), '=!<>~') > 0 Then
        Begin
            Result := I;
            Exit;
        End;
End;

{ FilterOpText - the condition's operator: = != < > <= >= ~ !~, '' for   }
{ none or a bare '!'.                                                      }
Function FilterOpText(Condition : String) : String;
Var
    P : Integer;
    Two, One : String;
Begin
    Result := '';
    P := FilterOpPos(Condition);
    If P = 0 Then Exit;
    Two := Copy(Condition, P, 2);
    One := Copy(Condition, P, 1);
    If One <> '!' Then Result := One;
    If (Two = '!=') Or (Two = '<=') Or (Two = '>=') Or (Two = '!~') Then
        Result := Two;
End;

Function FilterProblem(FilterStr : String) : String;
Var
    Remaining, Condition, PropName, Ch : String;
    PipePos, EqPos, I : Integer;
    Ok : Boolean;
Begin
    Result := '';
    Remaining := FilterStr;
    While Remaining <> '' Do
    Begin
        PipePos := Pos('|', Remaining);
        If PipePos > 0 Then
        Begin
            Condition := Copy(Remaining, 1, PipePos - 1);
            Remaining := Copy(Remaining, PipePos + 1, Length(Remaining));
        End
        Else
        Begin
            Condition := Remaining;
            Remaining := '';
        End;
        If Trim(Condition) = '' Then Continue;
        EqPos := FilterOpPos(Condition);
        Ok := (EqPos > 1) And (FilterOpText(Condition) <> '');
        If Ok Then
        Begin
            PropName := Copy(Condition, 1, EqPos - 1);
            For I := 1 To Length(PropName) Do
            Begin
                Ch := Copy(PropName, I, 1);
                If Pos(Ch, 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_.') = 0 Then
                    Ok := False;
            End;
        End;
        If Not Ok Then
        Begin
            Result := Condition;
            Exit;
        End;
    End;
End;

Function BadFilterMessage(Condition : String) : String;
Var
    Hint : String;
Begin
    Hint := '';
    If (Pos('=', Condition) = 0) And (Pos('(', Condition) = 0)
       And (Pos(' ', Trim(Condition)) = 0) Then
        Hint := 'For a true/false property write ' + Trim(Condition) + '=true. ';
    Result := 'Filter condition "' + Condition + '" is not Name=Value. A filter '
        + 'is Name=Value conditions joined by |, each matched exactly (also '
        + 'Name!=Value, Name<Value, >, <=, >= on numbers, and Name~pattern / '
        + 'Name!~pattern with * and ? wildcards); Altium query '
        + 'expressions (OnLayer(...), Or, And) and bare names are not understood. '
        + Hint + 'Nothing was matched or changed.';
End;

Function FloatToJsonStr(Value : Double) : String;
Var
    Sep, Ch, Swapped : String;
    I : Integer;
Begin
    { Locale-agnostic float -> string. Delphi FloatToStr respects the global
      DecimalSeparator, so on a comma-decimal system it produces '90,0',
      which is not valid JSON.

      NO GLOBAL IS MUTATED. This used to set DecimalSeparator to '.' for the
      duration of the call and restore it after. That works, but it leaves a
      window in which a global the whole application shares has been changed
      underneath it, and the window gets wider every time another call site
      starts using this wrapper. Converting first and swapping the separator
      character afterwards has no window at all.

      Swapping is complete because FloatToStr emits only digits, a sign, an
      exponent 'E' and the single decimal separator. It never emits a
      thousands separator, which is FloatToStrF with ffNumber.

      NAN AND INF ARE NOT JSON. FloatToStr writes them for a failed
      computation, and the whole reply then failed to parse, which the
      bridge could only report as a crash mid-write. They go out as null. }
    Result := FloatToStr(Value);
    If (Pos('NAN', UpperCase(Result)) > 0) Or (Pos('INF', UpperCase(Result)) > 0) Then
    Begin
        Result := 'null';
        Exit;
    End;
    Sep := DecimalSeparator;
    If Sep <> '.' Then
    Begin
        Swapped := '';
        For I := 1 To Length(Result) Do
        Begin
            Ch := Copy(Result, I, 1);
            If Ch = Sep Then Ch := '.';
            Swapped := Swapped + Ch;
        End;
        Result := Swapped;
    End;
End;

{ HexNibble / CodeUnitHex4 / EscapeJsonString MUST be defined before the JSON}
{ prop builders below, which call EscapeJsonString. DelphiScript resolves     }
{ identifiers top-down within a unit and has no Forward declarations, so a    }
{ callee defined later in the file is "Undeclared identifier" at the caller.  }
Function HexNibble(N : Integer) : String;
Begin
    If N < 10 Then Result := Chr(Ord('0') + N)
    Else Result := Chr(Ord('A') + (N - 10));
End;

{ All four hex digits of one UTF-16 code unit. Strings are UTF-16 here, so  }
{ Ord of a CJK character is above 255; writing '00' plus the low byte sent }
{ U+4E2D back as U+002D. A character outside the BMP is two code units and }
{ comes out as its surrogate pair, which JSON readers join.                }
Function CodeUnitHex4(B : Integer) : String;
Begin
    Result := HexNibble((B Shr 12) And $F) + HexNibble((B Shr 8) And $F)
        + HexNibble((B Shr 4) And $F) + HexNibble(B And $F);
End;

Function EscapeJsonString(S : String) : String;
Var
    Tmp : String;
    I, O : Integer;
    Ch : String;
    NeedsCharLoop : Boolean;
Begin
    Result := '';
    // Defensive conversion: DelphiScript lets Variants flow into a
    // parameter declared `String`. If a caller accidentally passes a
    // compound interface (e.g. Comp.Designator returning ISch_Parameter),
    // the implicit Dispatch->OleStr conversion fails. Wrap so a bad caller
    // gets an empty string instead of crashing the polling loop.
    Try
        Tmp := S;
    Except
        Exit;
    End;

    // Fast path: scan once for any byte that needs the slow per-char loop.
    // The vast majority of escaped strings are pure ASCII (designators,
    // file paths, layer names) and stay on the fast path.
    NeedsCharLoop := False;
    For I := 1 To Length(Tmp) Do
    Begin
        O := Ord(Tmp[I]);
        If (O >= 128) Or ((O < 32) And (O <> 9) And (O <> 10) And (O <> 13)) Then
        Begin
            NeedsCharLoop := True;
            Break;
        End;
    End;

    If Not NeedsCharLoop Then
    Begin
        Tmp := StringReplace(Tmp, '\', '\\', -1);
        Tmp := StringReplace(Tmp, '"', '\"', -1);
        Tmp := StringReplace(Tmp, #13, '\r', -1);
        Tmp := StringReplace(Tmp, #10, '\n', -1);
        Tmp := StringReplace(Tmp, #9, '\t', -1);
        Result := Tmp;
        Exit;
    End;

    // Slow path: char-by-char with \uXXXX for any non-ASCII character, all
    // four digits of its UTF-16 code unit. The escape produces valid JSON
    // consumable as UTF-8 by any reader, so the response file is always
    // pure ASCII whatever codepage SaveToFile writes in.
    For I := 1 To Length(Tmp) Do
    Begin
        Ch := Copy(Tmp, I, 1);
        O := Ord(Ch[1]);
        If O >= 128 Then
            Result := Result + '\u' + CodeUnitHex4(O)
        Else If O = Ord('\') Then Result := Result + '\\'
        Else If O = Ord('"') Then Result := Result + '\"'
        Else If O = 13 Then Result := Result + '\r'
        Else If O = 10 Then Result := Result + '\n'
        Else If O = 9 Then Result := Result + '\t'
        Else If O = 8 Then Result := Result + '\b'
        Else If O = 12 Then Result := Result + '\f'
        Else If O < 32 Then Result := Result + '\u' + CodeUnitHex4(O)
        Else Result := Result + Ch;
    End;
End;

{..............................................................................}
{ JSON prop builders. Each returns a `"name":value` fragment ready to be     }
{ joined with comma separators into an object body. Replaces hand-rolled    }
{ `'"' + EscapeJsonString(...) + '":"' + EscapeJsonString(...) + '"'`        }
{ patterns scattered across the codebase. Cuts escape-at-the-seams bugs in  }
{ long response bodies (every key + every string value goes through         }
{ EscapeJsonString exactly once).                                            }
{                                                                              }
{ Usage:                                                                       }
{   Body := JsonStr('designator', Des) + ',' +                                 }
{           JsonInt('pin_count', N)    + ',' +                                 }
{           JsonRaw('pins', PinsArray);                                        }
{   Result := JsonObj(Body);   // wraps Body in object braces                  }
{                                                                              }
{ JsonRaw is the escape hatch for nested objects/arrays whose body is        }
{ already a serialized string (no extra escaping applied).                   }
{..............................................................................}

Function JsonStr(Name, Value : String) : String;
Begin
    Result := '"' + EscapeJsonString(Name) + '":"' + EscapeJsonString(Value) + '"';
End;

{ AddFailReason - accumulate ONE per-item failure into a JSON array body.     }
{                                                                             }
{ The batch handlers used to answer a partly-failed run with nothing but a    }
{ count, so a caller was told "failed: 1" and given no way to find out which  }
{ item or why. Measured: lib_batch_rename and lib_batch_set_params both       }
{ refused a component that demonstrably existed, and the reply could not      }
{ distinguish a malformed line from an unresolvable name.                     }
{                                                                             }
{ Acc is the array BODY, without the enclosing brackets, so a caller wraps it }
{ with JsonRaw when emitting.                                                 }
Procedure AddFailReason(Var Acc : String; Item : String; Reason : String);
Begin
    If Acc <> '' Then Acc := Acc + ',';
    Acc := Acc + '{"item":"' + EscapeJsonString(Item)
        + '","reason":"' + EscapeJsonString(Reason) + '"}';
End;

{ The other half of the same reply: the things that DID happen.               }
{                                                                             }
{ A handler that reports only its failures is read as "everything else        }
{ worked", which is the assumption that keeps turning out to be wrong here.   }
{ Naming what changed makes a request that was accepted and ignored visible   }
{ as an absence rather than invisible as a success.                           }
{                                                                             }
{ Acc is the array BODY, without the enclosing brackets.                      }
Procedure AddChangedField(Var Acc : String; Name : String);
Begin
    If Acc <> '' Then Acc := Acc + ',';
    Acc := Acc + '"' + EscapeJsonString(Name) + '"';
End;

{..............................................................................}
{ Focus, saved and put back                                                    }
{                                                                              }
{ A LIBRARY READ MOVES THE ACTIVE DOCUMENT. Every lib_ handler that takes a    }
{ library_path focuses it with WorkspaceManager:OpenObject when it is not      }
{ already focused, because the PCBServer and SchServer accessors only ever     }
{ answer about the CURRENT document. For a write that is unavoidable. For a    }
{ read it is a side effect nobody asked for, and it does not announce itself.  }
{                                                                              }
{ MEASURED: lib_probe_footprint was called to inspect a footprint, which       }
{ silently focused the PcbLib, and the obj_switch_view 3d that followed        }
{ switched the LIBRARY into 3D rather than the board. The board looked         }
{ unchanged, the model looked absent, and the session went looking for a bug   }
{ in the placement that was not there.                                         }
{                                                                              }
{ The restore is deliberately NOT applied to writes. Library authoring is a    }
{ sequence of calls against a current component, so lib_add_pins and the       }
{ Lib_AddFootprint* family read the focus that the call before them left.      }
{ Putting it back after those would break the flow this bridge is built on.    }
{..............................................................................}

{ Splice a field into a finished response envelope.                           }
{                                                                             }
{ BuildSuccessResponse and BuildErrorResponse both emit an object carrying     }
{ protocol_version, id, success, data and error, in that order. The shape is   }
{ fixed and built in one place, and the last character is a                    }
{ closing brace. That makes appending a sibling of `data` safe in a way that   }
{ editing `data` itself would not be: data is whatever a hundred and fifty     }
{ handlers decided to return.                                                  }
{..............................................................................}
{ The follow-up a reply owes its caller                                        }
{                                                                              }
{ SOME EDITS ARE NOT FINISHED WHEN THE CALL RETURNS, and nothing said so.      }
{ Two shapes of it, both measured:                                             }
{                                                                              }
{   * A pour option is recorded and changes no copper until the polygon is     }
{     repoured. Reported from a live board as the setting "not applying".      }
{   * A library or board edit is real in memory and absent from disk until     }
{     app_save_all runs. Reads as a tool that silently did nothing.            }
{                                                                              }
{ In both, the tool did exactly what it was asked and the caller could not     }
{ tell that from having done nothing. A sentence in a docstring does not fix   }
{ that: it has to be found and believed BEFORE the call, and the moment it is  }
{ needed is after.                                                             }
{                                                                              }
{ So the reply carries it. A handler that knows its work needs a second step   }
{ says which one, and the dispatcher attaches it. Handlers with no follow-up   }
{ call nothing and pay nothing.                                                }
{..............................................................................}

Var
    _NextStepStr : String;

Procedure ResetNextStep(Dummy : Integer);
Begin
    _NextStepStr := '';
End;

Procedure NoteNextStep(Text : String);
Begin
    { First writer wins. A handler that delegates would otherwise have its
      own follow-up overwritten by the more general one underneath it, and
      the specific advice is the useful one. }
    If _NextStepStr = '' Then _NextStepStr := Text;
End;

Function PendingNextStep(Dummy : Integer): String;
Begin
    Result := _NextStepStr;
End;

Function AppendEnvelopeField(Envelope : String; FieldJson : String) : String;
Var
    L : Integer;
Begin
    Result := Envelope;
    If (FieldJson = '') Or (Envelope = '') Then Exit;
    L := Length(Envelope);
    If Copy(Envelope, L, 1) <> '}' Then Exit;
    Result := Copy(Envelope, 1, L - 1) + ',' + FieldJson + '}';
End;

Function CurrentFocusedDocPath(Dummy : Integer): String;
Var
    Workspace : IWorkspace;
    Doc : IDocument;
    View : IServerDocumentView;
Begin
    Result := '';
    Try
        Workspace := GetWorkspace;
        If Workspace <> Nil Then
        Begin
            Doc := Workspace.DM_FocusedDocument;
            If Doc <> Nil Then Result := Doc.DM_FullPath;
        End;
    Except End;
    If Result <> '' Then Exit;
    { No focused document: the editor's current view still names the one }
    { on screen, a free library outside every project included.          }
    Try
        View := Client.CurrentView;
        If View <> Nil Then Result := View.OwnerDocument.FileName;
    Except Result := ''; End;
End;

Procedure RestoreFocusedDoc(SavedPath : String);
Begin
    { Nothing to go back to, or never left. Both are the common case, and }
    { re-opening the document that is already focused would cost a        }
    { process call on every read for no reason.                            }
    If SavedPath = '' Then Exit;
    If UpperCase(CurrentFocusedDocPath(0)) = UpperCase(SavedPath) Then Exit;

    Try
        ResetParameters;
        AddStringParameter('ObjectKind', 'Document');
        AddStringParameter('FileName', SavedPath);
        RunProcess('WorkspaceManager:OpenObject');
    Except End;
End;

Function JsonInt(Name : String; Value : Integer) : String;
Begin
    Result := '"' + EscapeJsonString(Name) + '":' + IntToStr(Value);
End;

Function JsonFloat(Name : String; Value : Double) : String;
Begin
    Result := '"' + EscapeJsonString(Name) + '":' + FloatToJsonStr(Value);
End;

Function JsonBool(Name : String; Value : Boolean) : String;
Begin
    Result := '"' + EscapeJsonString(Name) + '":' + BoolToJsonStr(Value);
End;

Function JsonRaw(Name, RawValue : String) : String;
Begin
    { For nested objects/arrays already serialized as a string. Caller is    }
    { responsible for emitting valid JSON in RawValue (no escaping).         }
    Result := '"' + EscapeJsonString(Name) + '":' + RawValue;
End;

Function JsonNull(Name : String) : String;
Begin
    Result := '"' + EscapeJsonString(Name) + '":null';
End;

Function JsonObj(Body : String) : String;
Begin
    Result := '{' + Body + '}';
End;

Function JsonArr(Body : String) : String;
Begin
    Result := '[' + Body + ']';
End;

{..............................................................................}
{ Pin electrical-type <-> string converters. Used for JSON output of sch    }
{ geometry, and for parsing JSON pin specs when creating symbols. Keeps the }
{ enum vocabulary in one place instead of scattered If/Else If chains.      }
{ Verified against the Altium schematic API documentation; note that        }
{ Altium spells bidirectional as eElectricIO (NOT eElectricBiDir).           }
{..............................................................................}

Function PinElectricalToStr(Electrical : TPinElectrical) : String;
Begin
    If Electrical = eElectricInput Then Result := 'input'
    Else If Electrical = eElectricOutput Then Result := 'output'
    Else If Electrical = eElectricIO Then Result := 'io'
    Else If Electrical = eElectricPower Then Result := 'power'
    Else If Electrical = eElectricOpenCollector Then Result := 'open_collector'
    Else If Electrical = eElectricOpenEmitter Then Result := 'open_emitter'
    Else If Electrical = eElectricHiZ Then Result := 'hiz'
    Else Result := 'passive';   { eElectricPassive fallback covers unknown ords }
End;

Function StrToPinElectrical(S : String) : TPinElectrical;
Var
    LS : String;
Begin
    LS := LowerCase(Trim(S));
    { Accept Altium's raw enum name too (e.g. 'eElectricOutput'), not only the }
    { short human form, and drop underscores so 'open_collector' and          }
    { 'opencollector' both match.                                             }
    If Copy(LS, 1, 9) = 'eelectric' Then LS := Copy(LS, 10, Length(LS));
    LS := StringReplace(LS, '_', '', -1);

    If (LS = 'input') Or (LS = 'in') Then Result := eElectricInput
    Else If (LS = 'output') Or (LS = 'out') Then Result := eElectricOutput
    Else If (LS = 'io') Or (LS = 'bidir') Or (LS = 'bidirectional') Then Result := eElectricIO
    Else If LS = 'power' Then Result := eElectricPower
    Else If (LS = 'opencollector') Or (LS = 'oc') Then Result := eElectricOpenCollector
    Else If (LS = 'openemitter') Or (LS = 'oe') Then Result := eElectricOpenEmitter
    Else If (LS = 'hiz') Or (LS = 'tri') Or (LS = 'tristate') Then Result := eElectricHiZ
    Else Result := eElectricPassive;
End;

{..............................................................................}
{ Pin orientation (rotation) <-> degrees / string converters. Altium's       }
{ TRotationBy90 ordinals are eRotate0/90/180/270 with ord values 0..3;      }
{ multiplying the ord by 90 gives the degree value used in our JSON API.    }
{ String form matches Altium's compass-direction convention for symbol pins }
{ (pin "points" in this direction).                                          }
{..............................................................................}

Function OrientationToDegrees(Orient : TRotationBy90) : Integer;
Begin
    Result := Ord(Orient) * 90;
End;

Function DegreesToOrientation(Degrees : Integer) : TRotationBy90;
Begin
    { Normalize input to [0, 360) and snap to nearest 90. }
    Degrees := ((Degrees Mod 360) + 360) Mod 360;
    If Degrees >= 270 Then Result := eRotate270
    Else If Degrees >= 180 Then Result := eRotate180
    Else If Degrees >= 90 Then Result := eRotate90
    Else Result := eRotate0;
End;

Function StrToPinOrientation(S : String) : TRotationBy90;
Var
    LS : String;
Begin
    { Accept both compass words ("right" = pin points right = 0 deg) and a    }
    { raw degree value. The compass mapping follows Altium symbol convention. }
    LS := LowerCase(Trim(S));
    If (LS = 'right') Or (LS = '0') Then Result := eRotate0
    Else If (LS = 'up') Or (LS = '90') Then Result := eRotate90
    Else If (LS = 'left') Or (LS = '180') Then Result := eRotate180
    Else If (LS = 'down') Or (LS = '270') Then Result := eRotate270
    Else Result := DegreesToOrientation(StrToIntDef(LS, 0));
End;

{..............................................................................}
{ Power-port style <-> string converters. TPowerObjectStyle has the standard }
{ Altium variants for GND symbols (signal / power / earth), supply rails    }
{ (Bar / Arrow / Wave), and a generic Circle. Used when authoring power    }
{ ports programmatically and when auditing orientation / net-name rules.   }
{..............................................................................}

Function PowerStyleToStr(Style : TPowerObjectStyle) : String;
Begin
    If Style = ePowerCircle Then Result := 'circle'
    Else If Style = ePowerArrow Then Result := 'arrow'
    Else If Style = ePowerBar Then Result := 'bar'
    Else If Style = ePowerWave Then Result := 'wave'
    Else If Style = ePowerGndPower Then Result := 'gnd_power'
    Else If Style = ePowerGndSignal Then Result := 'gnd_signal'
    Else If Style = ePowerGndEarth Then Result := 'gnd_earth'
    Else Result := '';
End;

Function StrToPowerStyle(S : String) : TPowerObjectStyle;
Var
    LS : String;
Begin
    LS := LowerCase(Trim(S));
    If (LS = 'circle') Or (LS = 'gnd_circle') Then Result := ePowerCircle
    Else If LS = 'arrow' Then Result := ePowerArrow
    Else If (LS = 'bar') Or (LS = 'powerbar') Or (LS = 'rail') Then Result := ePowerBar
    Else If LS = 'wave' Then Result := ePowerWave
    Else If (LS = 'gnd_power') Or (LS = 'powergnd') Then Result := ePowerGndPower
    Else If (LS = 'gnd_signal') Or (LS = 'signalgnd') Or (LS = 'sgnd') Then Result := ePowerGndSignal
    Else If (LS = 'gnd_earth') Or (LS = 'earth') Or (LS = 'egnd') Then Result := ePowerGndEarth
    Else If (LS = 'gnd') Or (LS = 'ground') Then Result := ePowerGndPower  { common shorthand }
    Else Result := ePowerBar;  { sensible default for a supply rail }
End;

{ The style names the place_power_port handlers accept, exactly as sent. }
Function PowerPortStyleNames(Dummy : Integer) : String;
Begin
    Result := 'circle, arrow, bar, wave, gnd_power, gnd_signal, gnd_earth';
End;

Function IsGroundPortStyle(S : String) : Boolean;
Begin
    Result := (S = 'gnd_power') Or (S = 'gnd_signal') Or (S = 'gnd_earth');
End;

Function IsPowerPortStyle(S : String) : Boolean;
Begin
    Result := (S = 'circle') Or (S = 'arrow') Or (S = 'bar') Or (S = 'wave') Or
              IsGroundPortStyle(S);
End;

Function StrToBool(S : String) : Boolean;
Begin
    Result := (LowerCase(S) = 'true') Or (S = '1');
End;

{ True iff S is a plain (optionally negative) integer literal. Used to gate    }
{ StrToInt so a non-numeric value never raises EConvertError - the exception   }
{ was caught anyway, but Altium's IDE break-on-exception pops a modal that     }
{ blocks the polling loop.                                                     }
{ Whether StrToFloat can be handed this without raising.                      }
{                                                                             }
{ THE Try/Except AROUND StrToFloat IS NOT A GUARD. Altium's script IDE
  breaks on the exception BEFORE the handler runs, so a bad value stops
  the script on the StrToFloat line with an EConvertError dialog and takes
  the polling loop with it. Measured: a self-test passing 'abc' halted
  there, and the Except three lines below never ran.

  IsIntStr exists for exactly this reason on the integer side and says so.
  The float side was left on Try/Except alone, so any tool handed a
  non-numeric where it wanted a float had the same halt waiting for it:
  an arc angle, a standoff height, a model offset.

  Accepts a leading sign, digits, at most one '.', and an optional
  exponent. Deliberately does NOT accept ',' as a decimal separator:
  the caller forces '.' before parsing, so a comma is a bad value here
  whatever the machine's regional settings say. }
Function IsFloatStr(S : String) : Boolean;
Var
    I, StartPos : Integer;
    Dots, Digits, Exponents : Integer;
    Ch : String;
Begin
    S := Trim(S);
    Result := False;
    If S = '' Then Exit;
    StartPos := 1;
    If (S[1] = '-') Or (S[1] = '+') Then StartPos := 2;
    If StartPos > Length(S) Then Exit;

    Dots := 0;
    Digits := 0;
    Exponents := 0;
    For I := StartPos To Length(S) Do
    Begin
        Ch := Copy(S, I, 1);
        If (Ch >= '0') And (Ch <= '9') Then
            Digits := Digits + 1
        Else If Ch = '.' Then
        Begin
            Dots := Dots + 1;
            If Dots > 1 Then Exit;
            If Exponents > 0 Then Exit;   { 1e5.5 is not a number }
        End
        Else If (Ch = 'e') Or (Ch = 'E') Then
        Begin
            Exponents := Exponents + 1;
            If Exponents > 1 Then Exit;
            If Digits = 0 Then Exit;      { 'e5' has no mantissa }
            { A sign may follow the exponent, and a digit must. }
            If I = Length(S) Then Exit;
            Ch := Copy(S, I + 1, 1);
            If (Ch = '-') Or (Ch = '+') Then
            Begin
                If I + 1 = Length(S) Then Exit;
                Ch := Copy(S, I + 2, 1);
            End;
            If (Ch < '0') Or (Ch > '9') Then Exit;
        End
        Else
            Exit;                          { anything else is not a number }
    End;
    Result := Digits > 0;
End;

{ 0, 90, 180 or 270, a whole number of degrees: the turns an embedded     }
{ board array takes (#503). The text is checked as a number first.        }
Function IsQuarterTurn(S : String) : Boolean;
Var
    F : Double;
Begin
    Result := False;
    If Not IsFloatStr(S) Then Exit;
    F := StrToFloatDef(Trim(S), -1);
    Result := (F = 0) Or (F = 90) Or (F = 180) Or (F = 270);
End;

{..............................................................................}
{ IPC-4761 via structure types (#511): the "Via Features" type of a via in  }
{ Altium's Properties panel. The number is the position in Altium's own     }
{ list: 0 None, 1 Type1a, 2 Type1b, 3 Type2a, 4 Type2b, 5 Type3a, 6 Type3b,  }
{ 7 Type4a, 8 Type4b, 9 Type5, 10 Type6a, 11 Type6b, 12 Type7 (checked on   }
{ AD 26.12 against vias set by hand in the panel). A via never given a     }
{ type, and one set to None, has no structure object at all: both are 0.   }
{ Altium builds a typed via's feature list (tenting, covering, plugging,   }
{ filling, capping) from the number itself.                                }
{..............................................................................}

{ The short name of a type number ('none', 'type1a' .. 'type7'), '' outside }
{ 0 .. 12.                                                                  }
Function ViaStructureName(N : Integer) : String;
Begin
    Result := '';
    If N = 0 Then Result := 'none'
    Else If N = 1 Then Result := 'type1a'
    Else If N = 2 Then Result := 'type1b'
    Else If N = 3 Then Result := 'type2a'
    Else If N = 4 Then Result := 'type2b'
    Else If N = 5 Then Result := 'type3a'
    Else If N = 6 Then Result := 'type3b'
    Else If N = 7 Then Result := 'type4a'
    Else If N = 8 Then Result := 'type4b'
    Else If N = 9 Then Result := 'type5'
    Else If N = 10 Then Result := 'type6a'
    Else If N = 11 Then Result := 'type6b'
    Else If N = 12 Then Result := 'type7';
End;

{ What a type number does, in the words of Altium's list. }
Function ViaStructureLabel(N : Integer) : String;
Begin
    Result := '';
    If N = 0 Then Result := 'None'
    Else If (N = 1) Or (N = 2) Then Result := 'Tenting'
    Else If (N = 3) Or (N = 4) Then Result := 'Tenting & Covering'
    Else If (N = 5) Or (N = 6) Then Result := 'Plugging'
    Else If (N = 7) Or (N = 8) Then Result := 'Plugging & Covering'
    Else If N = 9 Then Result := 'Filling'
    Else If (N = 10) Or (N = 11) Then Result := 'Filling & Covering'
    Else If N = 12 Then Result := 'Filling & Capping';
End;

{ A type as a caller writes it: the number (0 .. 12) or a name, case,      }
{ spaces, '-' and '_' ignored, the 'type' prefix optional ('Type3a',        }
{ 'type 3a', '3a', 'none'). A bare number is always the NUMBER, so '5' is   }
{ Type3a and 'type5' is 9. -1 for anything else.                           }
Function ViaStructureCode(S : String) : Integer;
Var
    T, Ch : String;
    I, N : Integer;
    AllDigits : Boolean;
Begin
    Result := -1;
    T := LowerCase(Trim(S));
    T := StringReplace(T, ' ', '', -1);
    T := StringReplace(T, '-', '', -1);
    T := StringReplace(T, '_', '', -1);
    If T = '' Then Exit;
    AllDigits := True;
    For I := 1 To Length(T) Do
    Begin
        Ch := Copy(T, I, 1);
        If (Ch < '0') Or (Ch > '9') Then AllDigits := False;
    End;
    If AllDigits Then
    Begin
        { At most two digits before StrToInt, which raises past 32 bits. }
        If Length(T) > 2 Then Exit;
        N := StrToInt(T);
        If N <= 12 Then Result := N;
        Exit;
    End;
    If T = 'none' Then
    Begin
        Result := 0;
        Exit;
    End;
    If Copy(T, 1, 4) = 'type' Then T := Copy(T, 5, Length(T));
    For N := 1 To 12 Do
        If Copy(ViaStructureName(N), 5, 2) = T Then Result := N;
End;

{ A via's type number, 0 when it has no structure object, -1 when this     }
{ build cannot read it. Read through the structure object, the members     }
{ pcb.via_structures has always used.                                     }
Function ViaStructureOf(Via : IPCB_Via) : Integer;
Var
    VS : IPCB_ViaStructure;
    Code : Integer;
Begin
    Result := -1;
    { Library via reads ask this on any Altium. Where a version lacks the  }
    { member, asking stops the script, so an older one answers unreadable. }
    Code := AltiumVersionCode(0);
    If (Code > 0) And (Code < 2500) Then Exit;
    VS := Nil;
    Try VS := Via.ViaStructure; Except Exit; End;
    If VS = Nil Then
        Result := 0
    Else
        Try Result := VS.StructureType; Except Result := -1; End;
End;

{ Writes a type number (0 .. 12) to a via and reads it back; True when it   }
{ holds. The caller brackets it in BeginModify / EndModify.               }
Function ViaStructureSet(Via : IPCB_Via; N : Integer) : Boolean;
Begin
    Result := False;
    { The write has run on AD 26 only. An undeclared member stops the      }
    { script past any Try, so an older Altium is not asked.                }
    If AltiumVersionCode(0) < 2600 Then Exit;
    Try Via.ViaStructureType := N; Except Exit; End;
    Result := ViaStructureOf(Via) = N;
End;

{ The JSON fields of a type number: structure_type, structure (the short   }
{ name) and structure_label (Altium's words); null for an unreadable type.  }
Function ViaStructureFields(N : Integer) : String;
Begin
    If (N < 0) Or (N > 12) Then
        Result := '"structure_type":null,"structure":null,"structure_label":null'
    Else
        Result := '"structure_type":' + IntToStr(N)
            + ',"structure":"' + ViaStructureName(N) + '"'
            + ',"structure_label":"' + ViaStructureLabel(N) + '"';
End;

Function IsIntStr(S : String) : Boolean;
Var
    I, StartPos : Integer;
Begin
    S := Trim(S);
    Result := False;
    If S = '' Then Exit;
    StartPos := 1;
    If S[1] = '-' Then StartPos := 2;
    If StartPos > Length(S) Then Exit;   { a lone '-' is not an integer }
    For I := StartPos To Length(S) Do
        If (S[I] < '0') Or (S[I] > '9') Then Exit;
    Result := True;
End;

{..............................................................................}
{ IEEE pin-symbol (TIeeeSymbol) converters, used for the decoration drawn on  }
{ a pin's inner or outer edge: the inversion bubble on an active-low pin      }
{ (outer edge, 'dot') and the wedge on a clock pin (inner edge, 'clock').     }
{                                                                             }
{ These deliberately traffic in Integer, never in TIeeeSymbol. That type name }
{ appears nowhere else in this codebase, so whether DelphiScript declares it  }
{ is unverified, and an undeclared identifier in a signature faults at        }
{ runtime where Try/Except cannot catch it. Assigning a plain Integer to an   }
{ enum-typed property is already established here: Lib_AddPins sets           }
{ Pin.Orientation (a TRotationBy90) from Rotation Div 90.                     }
{                                                                             }
{ Position in IeeeSymbolNames IS the enum ordinal, so the two converters      }
{ below cannot disagree. Order verified against the schematic API types       }
{ reference (TIeeeSymbol, 35 members, eNoSymbol = 0).                         }
{..............................................................................}

{ Delete every occurrence of one character. Written out rather than calling  }
{ StringReplace because DelphiScript spells the replace-all flag as the      }
{ integer -1 while Free Pascal wants a TReplaceFlags set, and these routines }
{ are compiled by BOTH: tests/cross_validate_pascal.pas carries them         }
{ verbatim so a real Pascal compiler can check them without Altium.          }
Function StripChar(S : String; C : Char) : String;
Var
    I : Integer;
Begin
    Result := '';
    For I := 1 To Length(S) Do
        If S[I] <> C Then Result := Result + S[I];
End;

Function IeeeSymbolNames(Dummy : Integer): String;
Begin
    Result :=
        'no_symbol|dot|right_left_signal_flow|clock|active_low_input|' +
        'analog_signal_in|not_logic_connection|shift_right|postponed_output|' +
        'open_collector|hiz|high_current|pulse|schmitt|delay|group_line|' +
        'group_bin|active_low_output|pi_symbol|greater_equal|less_equal|' +
        'sigma|open_collector_pullup|open_emitter|open_emitter_pullup|' +
        'digital_signal_in|and|invertor|or|xor|shift_left|input_output|' +
        'open_circuit_output|left_right_signal_flow|bidirectional_signal_flow';
End;

Function IeeeSymbolToStr(V : Integer) : String;
Var
    Names, Tok : String;
    I, P : Integer;
Begin
    { Unknown ordinals report as 'no_symbol' rather than raising: this feeds }
    { JSON output, where a bad read must not abort the whole response.       }
    Result := 'no_symbol';
    If V <= 0 Then Exit;
    Names := IeeeSymbolNames(0) + '|';
    I := 0;
    While Names <> '' Do
    Begin
        P := Pos('|', Names);
        If P = 0 Then Break;
        Tok := Copy(Names, 1, P - 1);
        Names := Copy(Names, P + 1, Length(Names));
        If I = V Then
        Begin
            Result := Tok;
            Exit;
        End;
        I := I + 1;
    End;
End;

Function StrToIeeeSymbol(S : String) : Integer;
Var
    LS, Compact, Names, Tok : String;
    I, P : Integer;
Begin
    Result := 0;
    LS := LowerCase(Trim(S));
    If LS = '' Then Exit;

    { A bare ordinal is accepted so a caller can reach any TIeeeSymbol member, }
    { including the ones with no friendly alias spelled out below.             }
    If IsIntStr(LS) Then
    Begin
        Result := StrToIntDef(LS, 0);
        If (Result < 0) Or (Result > 34) Then Result := 0;
        Exit;
    End;

    { Friendly aliases for the two that carry real schematic meaning. KiCad   }
    { and most part libraries describe these as "inverted" and "clock".       }
    Compact := StripChar(LS, '_');
    If (Compact = 'inverted') Or (Compact = 'inversion') Or (Compact = 'bubble')
        Or (Compact = 'activelow') Or (Compact = 'negated') Then
    Begin
        Result := 1;    { eDot }
        Exit;
    End;
    If Compact = 'clk' Then
    Begin
        Result := 3;    { eClock }
        Exit;
    End;

    { Altium's raw enum spelling ('eActiveLowInput') differs from the         }
    { canonical name only by a leading 'e', so retry once with it stripped.   }
    Names := IeeeSymbolNames(0) + '|';
    I := 0;
    While Names <> '' Do
    Begin
        P := Pos('|', Names);
        If P = 0 Then Break;
        Tok := StripChar(Copy(Names, 1, P - 1), '_');
        Names := Copy(Names, P + 1, Length(Names));
        If Compact = Tok Then
        Begin
            Result := I;
            Exit;
        End;
        If (Length(Compact) > 1) And (Compact[1] = 'e') Then
            If Copy(Compact, 2, Length(Compact)) = Tok Then
            Begin
                Result := I;
                Exit;
            End;
        I := I + 1;
    End;
End;

Function StrToFloatDef(S : String; Default : Double) : Double;
Var
    Sep, Ch, Work : String;
    I : Integer;
Begin
    { Locale-agnostic float parsing. JSON always uses '.' as the decimal      }
    { separator regardless of the user's Windows regional settings, but Delphi}
    { StrToFloat respects the global DecimalSeparator, so on a system with    }
    { comma-as-decimal (much of Europe) parsing "90.0" silently fails and     }
    { the default value comes back instead. The string is reshaped into the   }
    { form THIS locale parses and the global is never touched; forcing the    }
    { separator and restoring it was the earlier approach and is now          }
    { forbidden by test_the_wrappers_do_not_mutate_the_global_separator.      }
    If (S = '') Or (S = 'null') Then
    Begin
        Result := Default;
        Exit;
    End;
    { PRE-CHECKED, not merely guarded. The Try/Except below cannot save
      the session: the script IDE breaks on the exception before the
      handler runs, so a value like 'abc' halts on the StrToFloat line
      behind an EConvertError dialog and the polling loop stops with it.
      StrToIntDef has carried this pre-check for the same reason. }
    If Not IsFloatStr(S) Then
    Begin
        Result := Default;
        Exit;
    End;

    { IsFloatStr above guarantees S is in dot form, so the conversion is
      done by putting it into the form THIS locale parses rather than by
      forcing the locale to match the string. Same reasoning as the emit
      side: no global is touched, so there is no window.

      The Try/Except is kept as a backstop and should now be unreachable:
      a pre-validated, locale-formed string does not raise EConvertError.
      It is deliberately not relied on, because the script engine surfaces
      an RTL conversion error as a modal before the handler runs. }
    Sep := DecimalSeparator;
    Work := S;
    If Sep <> '.' Then
    Begin
        Work := '';
        For I := 1 To Length(S) Do
        Begin
            Ch := Copy(S, I, 1);
            If Ch = '.' Then Ch := Sep;
            Work := Work + Ch;
        End;
    End;

    Try
        Result := StrToFloat(Work);
    Except
        Result := Default;
    End;
End;

{ FilterWildMatch - whether Actual matches Pattern, case ignored: * is any }
{ run of characters (none too), ? exactly one, anything else itself. One   }
{ pass with a single backtrack point (the last *), so a pattern of many    }
{ stars costs no more than one: no recursion, nothing to blow up.          }
Function FilterWildMatch(Actual, Pattern : String) : Boolean;
Var
    S, P, PC : String;
    SPos, PPos, StarP, StarS, SLen, PLen : Integer;
Begin
    S := UpperCase(Actual);
    P := UpperCase(Pattern);
    SLen := Length(S);
    PLen := Length(P);
    SPos := 1;
    PPos := 1;
    StarP := 0;
    StarS := 0;
    While SPos <= SLen Do
    Begin
        PC := '';
        If PPos <= PLen Then PC := Copy(P, PPos, 1);
        If PC = '*' Then
        Begin
            StarP := PPos;
            StarS := SPos;
            Inc(PPos);
        End
        Else If (PC <> '') And ((PC = '?') Or (PC = Copy(S, SPos, 1))) Then
        Begin
            Inc(SPos);
            Inc(PPos);
        End
        Else If StarP > 0 Then
        Begin
            { the last * takes one more character; retry from after it }
            PPos := StarP + 1;
            Inc(StarS);
            SPos := StarS;
        End
        Else
        Begin
            Result := False;
            Exit;
        End;
    End;
    While (PPos <= PLen) And (Copy(P, PPos, 1) = '*') Do Inc(PPos);
    Result := PPos > PLen;
End;

{ FilterNumbersEqual - whether two filter values are the same NUMBER.    }
{ A comma is read as the decimal point and spaces are ignored; both must  }
{ be numbers (IsFloatStr, so nothing here can raise) and agree to half a  }
{ unit in the fourth decimal (0.00005), the finest a length is printed    }
{ in. So 9000, 9000.0, 9000,00 and 09000 are one value; abc is no number  }
{ and equals nothing. Used by the PCB and schematic matchers for          }
{ properties they KNOW are numbers (a length, a colour, an ordinal):      }
{ applied to a text it would make a designator 01 equal 1.                }
Function FilterNumbersEqual(Actual, Expected : String) : Boolean;
Var
    A, E, Ch : String;
    I : Integer;
Begin
    Result := False;
    A := '';
    For I := 1 To Length(Actual) Do
    Begin
        Ch := Copy(Actual, I, 1);
        If Ch = ',' Then Ch := '.';
        A := A + Ch;
    End;
    E := '';
    For I := 1 To Length(Expected) Do
    Begin
        Ch := Copy(Expected, I, 1);
        If Ch = ',' Then Ch := '.';
        E := E + Ch;
    End;
    A := Trim(A);
    E := Trim(E);
    If Not IsFloatStr(A) Then Exit;
    If Not IsFloatStr(E) Then Exit;
    Result := Abs(StrToFloatDef(A, 0) - StrToFloatDef(E, 0)) < 0.00005;
End;

{ FilterOpHolds - whether Actual stands in relation Op to Expected. Equal }
{ is the caller's own equality (a PCB length matches within half a unit). }
{ < > <= >= compare numbers ('.' or ',' decimal); a value that is not a   }
{ number matches none of them. ~ and !~ match a wildcard pattern           }
{ (FilterWildMatch); = stays exact, so a name holding a literal * or ?     }
{ still matches only itself.                                               }
Function FilterOpHolds(Op, Actual, Expected : String; Equal : Boolean) : Boolean;
Var
    A, E, Ch : String;
    I : Integer;
    AV, EV : Double;
Begin
    If Op = '=' Then Begin Result := Equal; Exit; End;
    If Op = '!=' Then Begin Result := Not Equal; Exit; End;
    If Op = '~' Then Begin Result := FilterWildMatch(Actual, Expected); Exit; End;
    If Op = '!~' Then Begin Result := Not FilterWildMatch(Actual, Expected); Exit; End;
    Result := False;
    A := '';
    For I := 1 To Length(Actual) Do
    Begin
        Ch := Copy(Actual, I, 1);
        If Ch = ',' Then Ch := '.';
        A := A + Ch;
    End;
    E := '';
    For I := 1 To Length(Expected) Do
    Begin
        Ch := Copy(Expected, I, 1);
        If Ch = ',' Then Ch := '.';
        E := E + Ch;
    End;
    A := Trim(A);
    E := Trim(E);
    If Not IsFloatStr(A) Then Exit;
    If Not IsFloatStr(E) Then Exit;
    AV := StrToFloatDef(A, 0);
    EV := StrToFloatDef(E, 0);
    If Op = '<' Then Result := AV < EV;
    If Op = '>' Then Result := AV > EV;
    If Op = '<=' Then Result := AV <= EV;
    If Op = '>=' Then Result := AV >= EV;
End;

{ The first length a rule's Descriptor states, in mils, or -1 when it     }
{ states none. A descriptor carries the rule's value, as in "Clearance     }
{ Constraint (Gap=6mil) (All),(All)", in the board's units. The silk rules }
{ publish no typed member this code has verified, so their clearance is    }
{ read from here rather than through an interface that could halt the      }
{ polling loop. Units: mil, mm, in.                                        }
Function GapMilsFromDescriptor(Desc : String) : Double;
Var
    I, J : Integer;
    Num, Rest, Unt : String;
    V : Double;
Begin
    Result := -1;
    I := Pos('=', Desc);
    While I > 0 Do
    Begin
        Rest := Copy(Desc, I + 1, Length(Desc));
        J := 1;
        Num := '';
        While (J <= Length(Rest)) And (Pos(Copy(Rest, J, 1), '0123456789.') > 0) Do
        Begin
            Num := Num + Copy(Rest, J, 1);
            J := J + 1;
        End;
        If (Num <> '') And IsFloatStr(Num) Then
        Begin
            V := StrToFloatDef(Num, -1);
            Unt := LowerCase(Copy(Rest, J, 3));
            If Unt = 'mil' Then
            Begin
                Result := V;
                Exit;
            End;
            If Copy(Unt, 1, 2) = 'mm' Then
            Begin
                Result := V / 0.0254;
                Exit;
            End;
            If Copy(Unt, 1, 2) = 'in' Then
            Begin
                Result := V * 1000.0;
                Exit;
            End;
        End;
        Desc := Copy(Desc, I + 1, Length(Desc));
        I := Pos('=', Desc);
    End;
End;

Function StrToIntDef(S : String; Default : Integer) : Integer;
Begin
    { Guard the conversion: a non-integer value (blank, 'null', or a symbolic  }
    { token like 'eElectricOutput') returns Default WITHOUT calling StrToInt,  }
    { so no EConvertError is raised. The Try/Except stays as a backstop.       }
    If Not IsIntStr(S) Then
        Result := Default
    Else
    Begin
        Try
            Result := StrToInt(S);
        Except
            Result := Default;
        End;
    End;
End;

{ Resolve an electrical-type value to the integer ordinal assigned directly to }
{ ISch_Pin.Electrical. Accepts an integer ('2'), the human form ('output') or }
{ Altium's raw enum name ('eElectricOutput'). Never raises. Round-trips with   }
{ GetSchProperty('Electrical'), which returns IntToStr(Obj.Electrical).        }
Function ElectricalOrdinal(Value : String) : Integer;
Begin
    If IsIntStr(Value) Then Result := StrToIntDef(Value, 0)
    Else Result := Ord(StrToPinElectrical(Value));
End;

// UnescapeJsonString is defined in Main.pas (compiles first)
// and applied automatically inside ExtractJsonValue for string values.

Function GetLayerFromString(LayerStr : String) : TLayer;
Begin
    Case LayerStr Of
        'TopLayer':        Result := eTopLayer;
        'MidLayer1':       Result := eMidLayer1;
        'MidLayer2':       Result := eMidLayer2;
        'MidLayer3':       Result := eMidLayer3;
        'MidLayer4':       Result := eMidLayer4;
        'MidLayer5':       Result := eMidLayer5;
        'MidLayer6':       Result := eMidLayer6;
        'MidLayer7':       Result := eMidLayer7;
        'MidLayer8':       Result := eMidLayer8;
        'MidLayer9':       Result := eMidLayer9;
        'MidLayer10':      Result := eMidLayer10;
        'MidLayer11':      Result := eMidLayer11;
        'MidLayer12':      Result := eMidLayer12;
        'MidLayer13':      Result := eMidLayer13;
        'MidLayer14':      Result := eMidLayer14;
        'MidLayer15':      Result := eMidLayer15;
        'MidLayer16':      Result := eMidLayer16;
        'MidLayer17':      Result := eMidLayer17;
        'MidLayer18':      Result := eMidLayer18;
        'MidLayer19':      Result := eMidLayer19;
        'MidLayer20':      Result := eMidLayer20;
        'MidLayer21':      Result := eMidLayer21;
        'MidLayer22':      Result := eMidLayer22;
        'MidLayer23':      Result := eMidLayer23;
        'MidLayer24':      Result := eMidLayer24;
        'MidLayer25':      Result := eMidLayer25;
        'MidLayer26':      Result := eMidLayer26;
        'MidLayer27':      Result := eMidLayer27;
        'MidLayer28':      Result := eMidLayer28;
        'MidLayer29':      Result := eMidLayer29;
        'MidLayer30':      Result := eMidLayer30;
        'BottomLayer':     Result := eBottomLayer;
        'TopOverlay':      Result := eTopOverlay;
        'BottomOverlay':   Result := eBottomOverlay;
        'TopPaste':        Result := eTopPaste;
        'BottomPaste':     Result := eBottomPaste;
        'TopSolder':       Result := eTopSolder;
        'BottomSolder':    Result := eBottomSolder;
        'InternalPlane1':  Result := eInternalPlane1;
        'InternalPlane2':  Result := eInternalPlane2;
        'InternalPlane3':  Result := eInternalPlane3;
        'InternalPlane4':  Result := eInternalPlane4;
        'InternalPlane5':  Result := eInternalPlane5;
        'InternalPlane6':  Result := eInternalPlane6;
        'InternalPlane7':  Result := eInternalPlane7;
        'InternalPlane8':  Result := eInternalPlane8;
        'InternalPlane9':  Result := eInternalPlane9;
        'InternalPlane10': Result := eInternalPlane10;
        'InternalPlane11': Result := eInternalPlane11;
        'InternalPlane12': Result := eInternalPlane12;
        'InternalPlane13': Result := eInternalPlane13;
        'InternalPlane14': Result := eInternalPlane14;
        'InternalPlane15': Result := eInternalPlane15;
        'InternalPlane16': Result := eInternalPlane16;
        'DrillGuide':      Result := eDrillGuide;
        'DrillDrawing':    Result := eDrillDrawing;
        'MultiLayer':      Result := eMultiLayer;
        'Mechanical1':     Result := eMechanical1;
        'Mechanical2':     Result := eMechanical2;
        'Mechanical3':     Result := eMechanical3;
        'Mechanical4':     Result := eMechanical4;
        'Mechanical5':     Result := eMechanical5;
        'Mechanical6':     Result := eMechanical6;
        'Mechanical7':     Result := eMechanical7;
        'Mechanical8':     Result := eMechanical8;
        'Mechanical9':     Result := eMechanical9;
        'Mechanical10':    Result := eMechanical10;
        'Mechanical11':    Result := eMechanical11;
        'Mechanical12':    Result := eMechanical12;
        'Mechanical13':    Result := eMechanical13;
        'Mechanical14':    Result := eMechanical14;
        'Mechanical15':    Result := eMechanical15;
        'Mechanical16':    Result := eMechanical16;
        'KeepOutLayer':    Result := eKeepOutLayer;
    Else
        Result := eTopLayer;
    End;
End;

Function GetLayerString(Layer : TLayer) : String;
Begin
    If Layer = eTopLayer Then Result := 'TopLayer'
    Else If Layer = eMidLayer1 Then Result := 'MidLayer1'
    Else If Layer = eMidLayer2 Then Result := 'MidLayer2'
    Else If Layer = eMidLayer3 Then Result := 'MidLayer3'
    Else If Layer = eMidLayer4 Then Result := 'MidLayer4'
    Else If Layer = eMidLayer5 Then Result := 'MidLayer5'
    Else If Layer = eMidLayer6 Then Result := 'MidLayer6'
    Else If Layer = eMidLayer7 Then Result := 'MidLayer7'
    Else If Layer = eMidLayer8 Then Result := 'MidLayer8'
    Else If Layer = eMidLayer9 Then Result := 'MidLayer9'
    Else If Layer = eMidLayer10 Then Result := 'MidLayer10'
    Else If Layer = eMidLayer11 Then Result := 'MidLayer11'
    Else If Layer = eMidLayer12 Then Result := 'MidLayer12'
    Else If Layer = eMidLayer13 Then Result := 'MidLayer13'
    Else If Layer = eMidLayer14 Then Result := 'MidLayer14'
    Else If Layer = eMidLayer15 Then Result := 'MidLayer15'
    Else If Layer = eMidLayer16 Then Result := 'MidLayer16'
    Else If Layer = eMidLayer17 Then Result := 'MidLayer17'
    Else If Layer = eMidLayer18 Then Result := 'MidLayer18'
    Else If Layer = eMidLayer19 Then Result := 'MidLayer19'
    Else If Layer = eMidLayer20 Then Result := 'MidLayer20'
    Else If Layer = eMidLayer21 Then Result := 'MidLayer21'
    Else If Layer = eMidLayer22 Then Result := 'MidLayer22'
    Else If Layer = eMidLayer23 Then Result := 'MidLayer23'
    Else If Layer = eMidLayer24 Then Result := 'MidLayer24'
    Else If Layer = eMidLayer25 Then Result := 'MidLayer25'
    Else If Layer = eMidLayer26 Then Result := 'MidLayer26'
    Else If Layer = eMidLayer27 Then Result := 'MidLayer27'
    Else If Layer = eMidLayer28 Then Result := 'MidLayer28'
    Else If Layer = eMidLayer29 Then Result := 'MidLayer29'
    Else If Layer = eMidLayer30 Then Result := 'MidLayer30'
    Else If Layer = eBottomLayer Then Result := 'BottomLayer'
    Else If Layer = eTopOverlay Then Result := 'TopOverlay'
    Else If Layer = eBottomOverlay Then Result := 'BottomOverlay'
    Else If Layer = eTopPaste Then Result := 'TopPaste'
    Else If Layer = eBottomPaste Then Result := 'BottomPaste'
    Else If Layer = eTopSolder Then Result := 'TopSolder'
    Else If Layer = eBottomSolder Then Result := 'BottomSolder'
    Else If Layer = eInternalPlane1 Then Result := 'InternalPlane1'
    Else If Layer = eInternalPlane2 Then Result := 'InternalPlane2'
    Else If Layer = eInternalPlane3 Then Result := 'InternalPlane3'
    Else If Layer = eInternalPlane4 Then Result := 'InternalPlane4'
    Else If Layer = eInternalPlane5 Then Result := 'InternalPlane5'
    Else If Layer = eInternalPlane6 Then Result := 'InternalPlane6'
    Else If Layer = eInternalPlane7 Then Result := 'InternalPlane7'
    Else If Layer = eInternalPlane8 Then Result := 'InternalPlane8'
    Else If Layer = eInternalPlane9 Then Result := 'InternalPlane9'
    Else If Layer = eInternalPlane10 Then Result := 'InternalPlane10'
    Else If Layer = eInternalPlane11 Then Result := 'InternalPlane11'
    Else If Layer = eInternalPlane12 Then Result := 'InternalPlane12'
    Else If Layer = eInternalPlane13 Then Result := 'InternalPlane13'
    Else If Layer = eInternalPlane14 Then Result := 'InternalPlane14'
    Else If Layer = eInternalPlane15 Then Result := 'InternalPlane15'
    Else If Layer = eInternalPlane16 Then Result := 'InternalPlane16'
    Else If Layer = eDrillGuide Then Result := 'DrillGuide'
    Else If Layer = eDrillDrawing Then Result := 'DrillDrawing'
    Else If Layer = eMultiLayer Then Result := 'MultiLayer'
    Else If Layer = eMechanical1 Then Result := 'Mechanical1'
    Else If Layer = eMechanical2 Then Result := 'Mechanical2'
    Else If Layer = eMechanical3 Then Result := 'Mechanical3'
    Else If Layer = eMechanical4 Then Result := 'Mechanical4'
    Else If Layer = eMechanical5 Then Result := 'Mechanical5'
    Else If Layer = eMechanical6 Then Result := 'Mechanical6'
    Else If Layer = eMechanical7 Then Result := 'Mechanical7'
    Else If Layer = eMechanical8 Then Result := 'Mechanical8'
    Else If Layer = eMechanical9 Then Result := 'Mechanical9'
    Else If Layer = eMechanical10 Then Result := 'Mechanical10'
    Else If Layer = eMechanical11 Then Result := 'Mechanical11'
    Else If Layer = eMechanical12 Then Result := 'Mechanical12'
    Else If Layer = eMechanical13 Then Result := 'Mechanical13'
    Else If Layer = eMechanical14 Then Result := 'Mechanical14'
    Else If Layer = eMechanical15 Then Result := 'Mechanical15'
    Else If Layer = eMechanical16 Then Result := 'Mechanical16'
    Else If Layer = eKeepOutLayer Then Result := 'KeepOutLayer'
    Else Result := 'Unknown';
End;

{ GetLayerString, plus Mechanical17 and up, which it calls Unknown. The     }
{ number is taken from the layer's distance to Mechanical17 and kept only    }
{ when LayerUtils.MechanicalLayer gives the same layer back for it.          }
Function LayerDisplayName(Layer : TLayer) : String;
Var
    Base, Back : TLayer;
    N : Integer;
Begin
    Result := GetLayerString(Layer);
    If Result <> 'Unknown' Then Exit;
    Try
        Base := LayerUtils.MechanicalLayer(17);
        N := 17 + (Layer - Base);
        If (N >= 17) And (N <= 1024) Then
        Begin
            Back := LayerUtils.MechanicalLayer(N);
            If Back = Layer Then Result := 'Mechanical' + IntToStr(N);
        End;
    Except
        Result := 'Unknown';
    End;
End;

Function ExtractJsonArray(Json : String; Key : String) : String;
Var
    StartPos, EndPos : Integer;
    SearchKey : String;
    BracketCount : Integer;
Begin
    Result := '';
    SearchKey := '"' + Key + '"';
    StartPos := Pos(SearchKey, Json);
    If StartPos > 0 Then
    Begin
        StartPos := StartPos + Length(SearchKey);
        While (StartPos <= Length(Json)) And IsWhitespaceOrColon(Json, StartPos) Do
            Inc(StartPos);

        If (StartPos <= Length(Json)) And (Copy(Json, StartPos, 1) = '[') Then
        Begin
            EndPos := StartPos;
            BracketCount := 1;
            Inc(EndPos);
            While (EndPos <= Length(Json)) And (BracketCount > 0) Do
            Begin
                If Copy(Json, EndPos, 1) = '[' Then Inc(BracketCount)
                Else If Copy(Json, EndPos, 1) = ']' Then Dec(BracketCount);
                Inc(EndPos);
            End;
            Result := Copy(Json, StartPos, EndPos - StartPos);
        End;
    End;
End;

{..............................................................................}
{ Mechanical layer KIND: the property that says what a mechanical layer is    }
{ FOR, rather than what it is called. Courtyard, Assembly, 3D Body and the    }
{ rest. A renamed layer still has no kind, and every feature that resolves a  }
{ layer by purpose then skips it, so the outlines are drawn and nothing uses  }
{ them.                                                                        }
{                                                                              }
{ Carried as an Integer. The enum identifiers are not declared in this script  }
{ binding, and an undeclared identifier faults at RUN time on the user's board }
{ rather than being caught when the script loads.                              }
{                                                                              }
{ The numbering is the layer stack manager's own. 31 to 36 are unassigned,     }
{ which is why the map has a hole in it rather than an off-by-one.            }
{..............................................................................}

{ PCB object-type name to its TObjectId value, or -1 when unknown.            }
{                                                                              }
{ Lives HERE rather than beside the PCB iteration helpers because Library.pas  }
{ builds before PCBGeneric.pas. Calling it from there resolved to nothing at   }
{ runtime and took the scripting engine down with an access violation rather   }
{ than a compile error, since DelphiScript has no forward declarations.        }

{..............................................................................}
{ Object type names, spelled the way a caller actually spells them             }
{                                                                              }
{ MEASURED on a live board: one session asked for "Component", then "Sheet",   }
{ then "Sheet Symbol", then "SheetSymbol", and every one came back             }
{ INVALID_TYPE. Four attempts, four refusals, and not one of them said what    }
{ the accepted spelling was. The vocabulary is closed, exact and case          }
{ sensitive, and nothing published it at the point of failure.                 }
{                                                                              }
{ Normalising costs nothing and removes the whole class. The Altium name is    }
{ still the canonical one; this only means a caller who writes it in the       }
{ obvious way is understood rather than refused.                                }
{..............................................................................}

Function NormalizeTypeName(S : String) : String;
Begin
    Result := LowerCase(S);
    Result := StringReplace(Result, ' ', '', -1);
    Result := StringReplace(Result, '_', '', -1);
    Result := StringReplace(Result, '-', '', -1);
    { The leading 'e' is Altium's convention and the first thing a caller
      drops. A name that itself starts with 'e' (ellipse) loses its own
      first letter, so a caller that must match the bare name checks it
      before normalizing. }
    If (Length(Result) > 1) And (Copy(Result, 1, 1) = 'e') Then
        Result := Copy(Result, 2, Length(Result));
End;

Function ObjectTypeFromStringPCB(TypeStr : String) : Integer;
Var
    N : String;
Begin
    Result := -1;
    { Both the Altium spelling and the obvious one. "trackobject" and
      "track" both arrive here as the same normalised word. }
    N := NormalizeTypeName(TypeStr);
    If N = 'trackobject'         Then Result := eTrackObject
    Else If N = 'track'          Then Result := eTrackObject
    Else If N = 'padobject'      Then Result := ePadObject
    Else If N = 'pad'            Then Result := ePadObject
    Else If N = 'viaobject'      Then Result := eViaObject
    Else If N = 'via'            Then Result := eViaObject
    Else If N = 'componentobject' Then Result := eComponentObject
    Else If N = 'component'      Then Result := eComponentObject
    Else If N = 'arcobject'      Then Result := eArcObject
    Else If N = 'arc'            Then Result := eArcObject
    Else If N = 'fillobject'     Then Result := eFillObject
    Else If N = 'fill'           Then Result := eFillObject
    Else If N = 'textobject'     Then Result := eTextObject
    Else If N = 'text'           Then Result := eTextObject
    Else If N = 'polyobject'     Then Result := ePolyObject
    Else If N = 'poly'           Then Result := ePolyObject
    Else If N = 'polygon'        Then Result := ePolyObject
    Else If N = 'regionobject'   Then Result := eRegionObject
    Else If N = 'region'         Then Result := eRegionObject
    Else If N = 'ruleobject'     Then Result := eRuleObject
    Else If N = 'rule'           Then Result := eRuleObject
    Else If N = 'dimensionobject' Then Result := eDimensionObject
    Else If N = 'dimension'      Then Result := eDimensionObject
    { THE RATSNEST WAS UNREADABLE. pcb_get_unrouted_nets counts its lines  }
    { per net and nothing could say which two points a line joins, so an   }
    { unrouted count that disagreed with the layout engine's could not be  }
    { followed to the pads concerned.                                      }
    Else If N = 'connectionobject' Then Result := eConnectionObject
    Else If N = 'connection'     Then Result := eConnectionObject
    Else If N = 'ratsnest'       Then Result := eConnectionObject
    { A FREE 3D BODY WAS UNREACHABLE. pcb_place_3d_body could put one on
      a board and nothing could then find it, move it or take it off
      again, because this vocabulary is what obj_query, obj_modify and
      obj_delete resolve a type name through. Placement without removal
      is a worse tool than no placement at all: a body in the wrong spot
      had to be cleaned up in the editor by hand. }
    Else If N = 'componentbodyobject' Then Result := eComponentBodyObject
    Else If N = 'componentbody' Then Result := eComponentBodyObject
    Else If N = 'body'           Then Result := eComponentBodyObject
    Else If N = '3dbody'         Then Result := eComponentBodyObject
    { A plane's net lives on its split-plane regions as well as on the   }
    { layer; nothing could read them to see which net a plane carries.   }
    Else If N = 'splitplaneobject' Then Result := eSplitPlaneObject
    Else If N = 'splitplane'     Then Result := eSplitPlaneObject
    { An embedded board array (pcb_place_embedded_board): read, change and }
    { remove it like any other board object (#503). The name starts with  }
    { an e of its own, which NormalizeTypeName drops like the Altium e: the }
    { bare spellings arrive as mbeddedboard (the ellipse trap, #76).       }
    Else If N = 'embeddedboardobject' Then Result := eEmbeddedBoardObject
    Else If N = 'embeddedboard'  Then Result := eEmbeddedBoardObject
    Else If N = 'mbeddedboardobject' Then Result := eEmbeddedBoardObject
    Else If N = 'mbeddedboard'   Then Result := eEmbeddedBoardObject;
End;

{ What the refusal should have said. Listed from the resolver above so the
  two cannot drift: a message naming types the resolver does not accept is
  worse than no message. }
Function PCBObjectTypeNames(Dummy : Integer): String;
Begin
    Result := 'eTrackObject, ePadObject, eViaObject, eComponentObject, '
            + 'eArcObject, eFillObject, eTextObject, ePolyObject, '
            + 'eRegionObject, eRuleObject, eDimensionObject, '
            + 'eComponentBodyObject, eConnectionObject, eSplitPlaneObject, '
            + 'eEmbeddedBoardObject';
End;

{ Inverse of ObjectTypeFromStringPCB. Written here, next to it, so the
  two cannot disagree about what a type is called.

  It exists because PCB.pas called ObjectIDToObjectName, which no Altium
  version declares. DelphiScript compiles a function only when it is
  first CALLED, so the fault stayed hidden from May until a DRC
  violation report finally reached that line, and it halted the polling
  loop: an undeclared identifier is not catchable, and the Try/Except
  wrapped around the call did nothing.

  The name looked safe because it appears in reference/, but the only
  file there using it is a vendored copy of this project's own PCB.pas.
  The independent scripts define their own ObjectIDToString by hand,
  which is the tell that no builtin exists. }

Function ObjectIDToObjectName(Id : Integer) : String;
Begin
    If Id = eTrackObject             Then Result := 'track'
    Else If Id = ePadObject          Then Result := 'pad'
    Else If Id = eViaObject          Then Result := 'via'
    Else If Id = eComponentObject    Then Result := 'component'
    Else If Id = eArcObject          Then Result := 'arc'
    Else If Id = eFillObject         Then Result := 'fill'
    Else If Id = eComponentBodyObject Then Result := 'component_body'
    Else If Id = eTextObject         Then Result := 'text'
    Else If Id = ePolyObject         Then Result := 'polygon'
    Else If Id = eRegionObject       Then Result := 'region'
    Else If Id = eRuleObject         Then Result := 'rule'
    Else If Id = eDimensionObject    Then Result := 'dimension'
    Else If Id = eConnectionObject   Then Result := 'connection'
    Else If Id = eSplitPlaneObject   Then Result := 'split_plane'
    Else If Id = eEmbeddedBoardObject Then Result := 'embedded_board'
    Else Result := 'objectid_' + IntToStr(Id);
End;

Function MechKindToString(K : Integer) : String;
Begin
    Case K Of
        0  : Result := 'Not Set';
        1  : Result := 'Assembly Top';
        2  : Result := 'Assembly Bottom';
        3  : Result := 'Assembly Notes';
        4  : Result := 'Board';
        5  : Result := 'Coating Top';
        6  : Result := 'Coating Bottom';
        7  : Result := 'Component Center Top';
        8  : Result := 'Component Center Bottom';
        9  : Result := 'Component Outline Top';
        10 : Result := 'Component Outline Bottom';
        11 : Result := 'Courtyard Top';
        12 : Result := 'Courtyard Bottom';
        13 : Result := 'Designator Top';
        14 : Result := 'Designator Bottom';
        15 : Result := 'Dimensions';
        16 : Result := 'Dimensions Top';
        17 : Result := 'Dimensions Bottom';
        18 : Result := 'Fab Notes';
        19 : Result := 'Glue Points Top';
        20 : Result := 'Glue Points Bottom';
        21 : Result := 'Gold Plating Top';
        22 : Result := 'Gold Plating Bottom';
        23 : Result := 'Value Top';
        24 : Result := 'Value Bottom';
        25 : Result := 'V Cut';
        26 : Result := '3D Body Top';
        27 : Result := '3D Body Bottom';
        28 : Result := 'Route Tool Path';
        29 : Result := 'Sheet';
        30 : Result := 'Board Shape';
        37 : Result := 'Tenting Top';
        38 : Result := 'Tenting Bottom';
        39 : Result := 'Covering Top';
        40 : Result := 'Covering Bottom';
        41 : Result := 'Plugging Top';
        42 : Result := 'Plugging Bottom';
        43 : Result := 'Filling';
        44 : Result := 'Capping';
    Else
        Result := 'Unknown';
    End;
End;

{ A kind name or a bare number to its integer, or -1 when neither.            }
{ Numbers are accepted so a kind added by a later Altium release can still be }
{ set through this handler without waiting for the map above to catch up.     }

Function MechKindFromString(S : String) : Integer;
Var
    U, Candidate : String;
    I : Integer;
Begin
    Result := -1;
    U := UpperCase(Trim(S));
    If U = '' Then Exit;

    If IsIntStr(U) Then
    Begin
        I := StrToIntDef(U, -1);
        If (I >= 0) And (I <= 44) Then Result := I;
        Exit;
    End;

    For I := 0 To 44 Do
    Begin
        Candidate := MechKindToString(I);
        { 'Unknown' is what the map returns for the unassigned numbers, so    }
        { matching against it would quietly resolve to the first hole.        }
        If Candidate <> 'Unknown' Then
        Begin
            If UpperCase(Candidate) = U Then
            Begin
                Result := I;
                Exit;
            End;
        End;
    End;
End;

{ The kind currently on a mechanical layer, or -1 when the property is not    }
{ readable. AD17 and AD18 have no mechanical layer kinds at all, and the read }
{ faults there rather than returning zero.                                    }

Function ReadMechKind(LayerObj : IPCB_LayerObject_V7) : Integer;
Begin
    Result := -1;
    If LayerObj = Nil Then Exit;
    Try
        Result := LayerObj.Kind;
    Except
        Result := -1;
    End;
End;

{..............................................................................}
{ Mechanical layers above 16.                                                  }
{                                                                              }
{ GetLayerFromString knows Mechanical1 to Mechanical16, which is the legacy    }
{ set. A V9 stack goes to 1024, and a real library was found keeping eleven of }
{ its twelve named layers in the 17 to 28 range: Top 3D Body on Mechanical 21, }
{ Top Courtyard on 25, and so on. Every one of those was unreachable, so a     }
{ sweep applied the single layer that happened to sit below 16 and silently    }
{ skipped the rest.                                                            }
{                                                                              }
{ LayerUtils.MechanicalLayer(n) is the accessor that covers the full range.    }
{ It is guarded because this codebase has not used LayerUtils before, and an   }
{ identifier this binding does not declare faults at RUN time rather than      }
{ when the script loads.                                                       }
{                                                                              }
{ The identifiers encode as 16908288 + n, which is how Mechanical 21 reads as  }
{ 16908309 in a library file. Written in decimal deliberately: an eight digit  }
{ hex literal has silently aborted a unit in this dialect before.              }
{..............................................................................}

Function MechLayerIdBase(Dummy : Integer): Integer;
Begin
    Result := 16908288;
End;

{ The mechanical layer NUMBER a caller meant, or -1.                          }
{ Accepts "Mechanical21", "Mech21", "21", and the raw layer id.               }

Function ParseMechLayerNumber(S : String) : Integer;
Var
    T : String;
    I, Value : Integer;
Begin
    Result := -1;
    T := UpperCase(Trim(S));
    If T = '' Then Exit;

    T := StringReplace(T, ' ', '', MkSet(rfReplaceAll));
    If Copy(T, 1, 10) = 'MECHANICAL' Then
        T := Copy(T, 11, Length(T))
    Else If Copy(T, 1, 4) = 'MECH' Then
        T := Copy(T, 5, Length(T));

    If Not IsIntStr(T) Then Exit;
    Value := StrToIntDef(T, -1);
    If Value < 0 Then Exit;

    { A raw layer id, as stored in the file. }
    If Value > 1024 Then
    Begin
        If (Value > MechLayerIdBase(0)) And (Value <= MechLayerIdBase(0) + 1024) Then
            Result := Value - MechLayerIdBase(0);
        Exit;
    End;

    If (Value >= 1) And (Value <= 1024) Then Result := Value;
End;

{ The TLayer for a mechanical layer number, or eNoLayer.                      }

Function MechLayerFromNumber(N : Integer) : TLayer;
Begin
    Result := eNoLayer;
    If (N < 1) Or (N > 1024) Then Exit;
    If N <= 16 Then
    Begin
        Result := GetLayerFromString('Mechanical' + IntToStr(N));
        Exit;
    End;
    Try
        Result := LayerUtils.MechanicalLayer(N);
    Except
        Result := eNoLayer;
    End;
End;


{..............................................................................}
{ LAYER NAMES THAT COME FROM A CALLER.                                         }
{                                                                              }
{ GetLayerFromString above matches canonical space-free tokens ONLY, and its    }
{ Else branch answers eTopLayer for EVERY name it does not recognise. Handlers  }
{ fed that result straight into an object's Layer, so "Internal Plane 1" - the  }
{ exact spelling pcb_get_layer_stackup PRINTS - placed the object on the TOP    }
{ layer while the response echoed the REQUESTED name, so nothing looked wrong.  }
{ Measured on a real board: two full-board pours on different nets both landed  }
{ on TopLayer, each answering "placed":true, and shorted the board.             }
{                                                                              }
{ ResolveLayerId answers eNoLayer rather than guessing. Every handler that      }
{ takes a layer name from the caller MUST resolve through it, MUST report       }
{ eNoLayer as an error, and MUST echo the RESOLVED layer rather than the        }
{ string it was handed. Silently retargeting the top layer is the bug.          }
{                                                                              }
{ Resolution order, first hit wins:                                            }
{   1. the canonical token, but ONLY when GetLayerString round-trips it. That   }
{      round-trip is the guard: without it the eTopLayer Else branch comes      }
{      back as a confident wrong answer for any typo at all;                    }
{   2. MechanicalN / MechN, N up to 1024, by number;                            }
{   3. the copper stack's own layer names - exactly what get_layer_stackup      }
{      reports - compared with spaces stripped and case folded, so a renamed    }
{      plane or signal layer resolves;                                          }
{   4. the mechanical layers' names, read the same way; they are not part of    }
{      the FirstLayer/NextLayer walk.                                           }
{ The tokens come first because they cost nothing, and 3 and 4 read a name    }
{ off every layer to 1024: ~0.7 s on AD 25.8 for a token whose layer carries  }
{ another user name ("TopLayer" for a top copper named "L1 (TOP)"), paid by   }
{ every call that named it. A user name that spells ANOTHER layer's token     }
{ (Mechanical3 renamed "Mechanical15") now resolves to the token's layer.     }
{..............................................................................}

{ Spaces stripped and case folded: the form every comparison below uses, so    }
{ "Internal Plane 1", "InternalPlane1" and "internalplane1" are one name.      }

Function NormalizeLayerName(S : String) : String;
Begin
    Result := UpperCase(StripChar(Trim(S), ' '));
End;

{ The legacy layer whose canonical token is Wanted (upper case, no spaces),  }
{ or eNoLayer. GetLayerFromString is a case-sensitive Case, so 'midlayer3'   }
{ or 'multilayer' missed and went on to the user names (issue #211); the    }
{ legacy ids are 1 (TopLayer) to 74 (MultiLayer), and 80 leaves room.       }
Function CanonicalLayerByName(Wanted : String) : TLayer;
Var
    I : Integer;
Begin
    Result := eNoLayer;
    If (Wanted = '') Or (Wanted = 'UNKNOWN') Then Exit;
    For I := 1 To 80 Do
        If UpperCase(GetLayerString(I)) = Wanted Then
        Begin
            Result := I;
            Exit;
        End;
End;

Function ResolveLayerIdInStack(LayerStack : IPCB_LayerStack_V7; LayerName : String) : TLayer;
Var
    Obj : IPCB_LayerObject_V7;
    Stripped, Wanted, ThisName : String;
    Candidate, Lyr, Hit : TLayer;
    MechNum, MechN : Integer;
Begin
    Result := eNoLayer;
    Stripped := StripChar(Trim(LayerName), ' ');
    If Stripped = '' Then Exit;
    Wanted := UpperCase(Stripped);

    Candidate := GetLayerFromString(Stripped);
    If UpperCase(GetLayerString(Candidate)) = Wanted Then
    Begin
        Result := Candidate;
        Exit;
    End;
    Candidate := CanonicalLayerByName(Wanted);
    If Candidate <> eNoLayer Then
    Begin
        Result := Candidate;
        Exit;
    End;

    If Copy(Wanted, 1, 4) = 'MECH' Then
    Begin
        MechNum := ParseMechLayerNumber(Stripped);
        If MechNum > 0 Then
        Begin
            Result := MechLayerFromNumber(MechNum);
            If Result <> eNoLayer Then Exit;
        End;
    End;

    If LayerStack <> Nil Then
    Begin
        Obj := Nil;
        Try Obj := LayerStack.FirstLayer; Except Obj := Nil; End;
        While Obj <> Nil Do
        Begin
            ThisName := '';
            Try ThisName := Obj.Name; Except ThisName := ''; End;
            If NormalizeLayerName(ThisName) = Wanted Then
            Begin
                Hit := eNoLayer;
                Try Hit := Obj.LayerID; Except Hit := eNoLayer; End;
                If Hit <> eNoLayer Then
                Begin
                    Result := Hit;
                    Exit;
                End;
            End;
            Try Obj := LayerStack.NextLayer(Obj); Except Obj := Nil; End;
        End;

        { Every mechanical layer, not just the first 16: a user name on }
        { Mechanical17 or up resolved to nothing.                      }
        For MechN := 1 To 1024 Do
        Begin
            Lyr := MechLayerFromNumber(MechN);
            If Lyr = eNoLayer Then Break;
            Obj := Nil;
            Try Obj := LayerStack.LayerObject_V7[Lyr]; Except Obj := Nil; End;
            If Obj <> Nil Then
            Begin
                ThisName := '';
                Try ThisName := Obj.Name; Except ThisName := ''; End;
                If NormalizeLayerName(ThisName) = Wanted Then
                Begin
                    Result := Lyr;
                    Exit;
                End;
            End;
        End;
    End;
End;

{ The same resolution for the handlers that hold an IPCB_Board rather than a   }
{ stack. A board whose stack cannot be read still resolves canonical tokens.   }

Function ResolveLayerId(Board : IPCB_Board; LayerName : String) : TLayer;
Var
    LayerStack : IPCB_LayerStack_V7;
Begin
    LayerStack := Nil;
    If Board <> Nil Then
    Begin
        Try LayerStack := Board.LayerStack_V7; Except LayerStack := Nil; End;
    End;
    Result := ResolveLayerIdInStack(LayerStack, LayerName);
End;

{ ResolveLayerId once per NAME per call, for the handlers that place a list. }
{ The resolver matches user names first: the whole stack, then every       }
{ mechanical layer up to 1024, reading each one's name. A canonical token  }
{ whose layer carries another user name ("TopLayer" for a top copper named }
{ "L1 (TOP)", or "Mechanical15") is only tried after all of that. Measured  }
{ on AD 25.8: ~0.7 s for each such name, ~20 ms for a user name that hits;  }
{ a track's own creation is ~5 ms. Called per row, 1000 tracks on TopLayer }
{ held Altium for 12 minutes. Cache holds Chr(1) KEY Chr(2) ordinal Chr(1) }
{ per name seen, KEY in the resolver's own normalised form, so the answer  }
{ is the one the resolver gives. The caller starts it empty for each call: }
{ a layer renamed between calls is resolved afresh.                         }
{ The name AS GIVEN is stored too and looked up first: normalising walks   }
{ the name a character at a time in script, ~7 ms a row measured live, and }
{ a list repeats one spelling.                                             }
Function CachedLayerAt(Cache : String; Key : String) : Integer;
Var
    P, Q : Integer;
    Tail : String;
Begin
    Result := -1;
    P := Pos(Chr(1) + Key + Chr(2), Cache);
    If P = 0 Then Exit;
    Tail := Copy(Cache, P + Length(Key) + 2, Length(Cache));
    Q := Pos(Chr(1), Tail);
    Result := StrToIntDef(Copy(Tail, 1, Q - 1), 0);
End;

Function ResolveLayerIdCached(Board : IPCB_Board; LayerName : String;
    Var Cache : String) : TLayer;
Var
    Key : String;
    Hit : Integer;
Begin
    Hit := CachedLayerAt(Cache, LayerName);
    If Hit >= 0 Then
    Begin
        Result := Hit;
        Exit;
    End;
    Key := NormalizeLayerName(LayerName);
    Hit := CachedLayerAt(Cache, Key);
    If Hit >= 0 Then Result := Hit
    Else
    Begin
        Result := ResolveLayerId(Board, LayerName);
        Cache := Cache + Chr(1) + Key + Chr(2) + IntToStr(Result) + Chr(1);
    End;
    If LayerName <> Key Then
        Cache := Cache + Chr(1) + LayerName + Chr(2) + IntToStr(Result) + Chr(1);
End;

{ A VIA'S MASK WRITE LEAVES THE SPATIAL INDEX BEHIND (issue #208).         }
{                                                                            }
{ A via's bounding box includes its solder-mask expansion, and the mask is   }
{ written through the pad cache. The getters see the new box at once, but   }
{ the board's spatial index keeps the old one: neither the object's own     }
{ BeginModify / EndModify nor the PCBM_BeginModify / PCBM_EndModify robot   }
{ messages re-index it, so a spatial search by the new bounds finds nothing.}
{ Taking the via off the board and putting it back does, measured on AD    }
{ 26.11: the net stays, one Undo restores the old mask, and the via is      }
{ found by its bounds before and after. Call it after the write, outside    }
{ the object's modify bracket and inside the caller's PcbBeginEdit.         }
Procedure ReindexBoardObject(Board : IPCB_Board; Obj : IPCB_Primitive);
Begin
    If (Board = Nil) Or (Obj = Nil) Then Exit;
    Try
        Board.RemovePCBObject(Obj);
        Board.AddPCBObject(Obj);
    Except NoteWriteFailed('re-index an object on the board'); End;
End;

{ WHETHER THE BOARD'S SPATIAL INDEX HANDS OUT OBJ AT (X, Y). Searches by     }
{ area (obj_query by bounds, Altium's online DRC, pours, picking) go through }
{ that index; an object it does not hold there is invisible to them while    }
{ its own getters, and a board walk, still find it.                          }
Function BoardIndexFinds(Board : IPCB_Board; Obj : IPCB_Primitive;
    X, Y : TCoord) : Boolean;
Var
    Spatial : IPCB_SpatialIterator;
    Other : IPCB_Primitive;
    Key : String;
    Found : Boolean;
Begin
    Found := False;
    Key := IntToStr(Obj.I_ObjectAddress);
    Spatial := Board.SpatialIterator_Create;
    Try
        Spatial.AddFilter_ObjectSet(MkSet(Obj.ObjectId));
        Spatial.AddFilter_IPCB_LayerSet(LayerSet.AllLayers);
        Spatial.AddFilter_Area(X - 10, Y - 10, X + 10, Y + 10);
        Other := Spatial.FirstPCBObject;
        While (Other <> Nil) And Not Found Do
        Begin
            If IntToStr(Other.I_ObjectAddress) = Key Then Found := True
            Else Other := Spatial.NextPCBObject;
        End;
    Finally
        Board.SpatialIterator_Destroy(Spatial);
    End;
    Result := Found;
End;

{ WHERE THE INDEX HOLDS OBJ: bit 1 at the centre of its bounding box, bit 2 }
{ at two opposite corners of it, so 3 is the whole box and 0 is nowhere it }
{ is. MEASURED on AD 26.11 (a board just opened, nothing written): every  }
{ via whose mask comes from the rules reads 1, its index box narrower than }
{ the box BoundingRectangle reports, and taking it off the board and back  }
{ leaves it so. Altium indexes it that way; 1 is not stale. 0 is.          }
Function BoardIndexState(Board : IPCB_Board; Obj : IPCB_Primitive) : Integer;
Var
    BR : TCoordRect;
    State : Integer;
Begin
    State := 0;
    If (Board <> Nil) And (Obj <> Nil) Then
    Begin
        BR := Obj.BoundingRectangle;
        If BoardIndexFinds(Board, Obj, (BR.Left + BR.Right) Div 2,
            (BR.Bottom + BR.Top) Div 2) Then State := 1;
        If BoardIndexFinds(Board, Obj, BR.Left, BR.Bottom) Then
            If BoardIndexFinds(Board, Obj, BR.Right, BR.Top) Then
                State := State + 2;
    End;
    Result := State;
End;

{ A WRITE MAY NOT LEAVE A READ PATH WORSE THAN IT FOUND IT. Before is the    }
{ BoardIndexState read before the write; call this after the object's       }
{ modify bracket. Where the index now holds the object less than it did      }
{ (#208: a via's mask grew its box past the index entry), the object is      }
{ re-indexed. Returns 0 when nothing was lost, 1 when re-indexing put it     }
{ back, 2 when it was left alone (a component, polygon or dimension, or a    }
{ primitive one of them owns, is not taken off the board and put back), 3    }
{ when it is still worse after re-indexing.                                  }
Function EnsureIndexed(Board : IPCB_Board; Obj : IPCB_Primitive;
    Before : Integer) : Integer;
Var
    After : Integer;
Begin
    Result := 0;
    If (Board = Nil) Or (Obj = Nil) Then Exit;
    After := BoardIndexState(Board, Obj);
    If (After And Before) = Before Then Exit;
    Result := 2;
    If Obj.InComponent Or Obj.InPolygon Or Obj.InDimension Then Exit;
    If (Obj.ObjectId = eComponentObject) Or (Obj.ObjectId = ePolyObject)
        Or (Obj.ObjectId = eDimensionObject) Then Exit;
    ReindexBoardObject(Board, Obj);
    After := BoardIndexState(Board, Obj);
    If (After And Before) = Before Then Result := 1
    Else Result := 3;
End;

{ A PROGRAMMATIC SELECTION IGNORES THE EDITOR'S SELECTION FILTER.           }
{                                                                            }
{ The Selection Filter (the per-type toggles in the Properties panel) also   }
{ applies to Prim.Selected := True: for a type switched off there the        }
{ assignment is silently refused. Every caller that selects and then acts on }
{ the selection (a process such as PCB:Clear, or a count of what is now     }
{ selected) then did nothing for that type and still reported success.      }
{ Measured: with Tracks off in the filter a track was not selected, with     }
{ SelectedObjects_FilterDisabled True it was. A PcbLib passes its Board.     }
{ Off returns the previous value; Restore puts it back, always from a        }
{ Finally, so the user's filter is left as it was found.                     }

Function PcbSelectFilterOff(Board : IPCB_Board) : Boolean;
Begin
    Result := False;
    If Board = Nil Then Exit;
    Try Result := Board.SelectedObjects_FilterDisabled; Except Result := False; End;
    Try Board.SelectedObjects_FilterDisabled := True; Except NoteWriteFailed('turn the selection filter off (a selection may miss objects)'); End;
End;

Procedure PcbSelectFilterRestore(Board : IPCB_Board; Was : Boolean);
Begin
    If Board = Nil Then Exit;
    Try Board.SelectedObjects_FilterDisabled := Was; Except NoteWriteFailed('restore the selection filter'); End;
End;

{ Clears the board's selection and returns how many objects are left in it. }
{ Altium's own command leaves a part selected from a script on some boards,  }
{ so what it leaves is cleared one by one, from the end of the list.         }
Function PcbDeselectAll(Board : IPCB_Board) : Integer;
Var
    Obj : IPCB_Primitive;
    FilterWas : Boolean;
    I : Integer;
Begin
    Result := 0;
    If Board = Nil Then Exit;
    ResetParameters;
    AddStringParameter('Scope', 'All');
    RunProcess('PCB:DeSelect');
    If Board.SelectecObjectCount = 0 Then Exit;
    FilterWas := PcbSelectFilterOff(Board);
    Try
        For I := Board.SelectecObjectCount - 1 DownTo 0 Do
        Begin
            Obj := Nil;
            If I < Board.SelectecObjectCount Then Obj := Board.SelectecObject[I];
            If Obj <> Nil Then
            Begin
                Try Obj.Selected := False; Except NoteWriteFailed('clear the selection'); End;
            End;
        End;
    Finally
        PcbSelectFilterRestore(Board, FilterWas);
    End;
    Result := Board.SelectecObjectCount;
    Board.GraphicallyInvalidate;
End;

{ The names this board actually answers to, appended to an UNKNOWN_LAYER       }
{ message so the caller can correct the call without a second round trip.      }
{ Bounded: the stack's own names, then the mechanical layers' names.           }

Function BoardLayerNamesHint(Board : IPCB_Board) : String;
Var
    LayerStack : IPCB_LayerStack_V7;
    Obj : IPCB_LayerObject_V7;
    Names, ThisName : String;
    Lyr : TLayer;
    Count, Num : Integer;
    Enabled : Boolean;
Begin
    Names := '';
    Count := 0;
    LayerStack := Nil;
    If Board <> Nil Then
    Begin
        Try LayerStack := Board.LayerStack_V7; Except LayerStack := Nil; End;
    End;

    If LayerStack <> Nil Then
    Begin
        Obj := Nil;
        Try Obj := LayerStack.FirstLayer; Except Obj := Nil; End;
        While (Obj <> Nil) And (Count < 64) Do
        Begin
            ThisName := '';
            Try ThisName := Obj.Name; Except ThisName := ''; End;
            If ThisName <> '' Then
            Begin
                If Names <> '' Then Names := Names + ', ';
                Names := Names + ThisName;
                Inc(Count);
            End;
            Try Obj := LayerStack.NextLayer(Obj); Except Obj := Nil; End;
        End;

        { Mechanical1 to 16 as before; past 16 only the enabled ones, as a    }
        { board can hold up to 1024 and a layer used there was left out.     }
        For Num := 1 To 1024 Do
        Begin
            If Count >= 64 Then Break;
            Lyr := MechLayerFromNumber(Num);
            If Lyr <> eNoLayer Then
            Begin
                Obj := Nil;
                Try Obj := LayerStack.LayerObject_V7[Lyr]; Except Obj := Nil; End;
                Enabled := Num <= 16;
                If (Obj <> Nil) And Not Enabled Then
                Begin
                    Try Enabled := Obj.MechanicalLayerEnabled; Except Enabled := False; End;
                End;
                If (Obj <> Nil) And Enabled Then
                Begin
                    ThisName := '';
                    Try ThisName := Obj.Name; Except ThisName := ''; End;
                    If ThisName <> '' Then
                    Begin
                        If Names <> '' Then Names := Names + ', ';
                        Names := Names + ThisName;
                        Inc(Count);
                    End;
                End;
            End;
        End;
    End;

    If Names = '' Then
        Result := 'Valid names are canonical tokens such as TopLayer, '
            + 'BottomLayer, MidLayer1, InternalPlane1, TopOverlay, TopPaste, '
            + 'TopSolder, MultiLayer, KeepOutLayer, Mechanical1.'
    Else
        Result := 'Layers on this board: ' + Names
            + '. Canonical tokens are also accepted (TopLayer, MidLayer1, '
            + 'InternalPlane1, TopOverlay, TopPaste, TopSolder, MultiLayer, '
            + 'KeepOutLayer, Mechanical1 and up).';
End;
{..............................................................................}
{ Paired mechanical layer kinds.                                               }
{                                                                              }
{ Most kinds come as a Top and Bottom pair, and Altium refuses to set one      }
{ unless the two layers are joined as a LAYER PAIR first. Measured on a real   }
{ library: on a single layer in one call, "Fab Notes" and "Not Set" applied    }
{ and "Component Outline Top" was refused, with nothing else holding that      }
{ kind. Single kinds need no partner; paired ones do.                          }
{                                                                              }
{ Derived from the NAME rather than a second hardcoded table, so a kind added  }
{ by a later Altium release pairs correctly without another list to update.    }
{..............................................................................}

Function MechKindIsPaired(K : Integer) : Boolean;
Var
    S : String;
Begin
    S := MechKindToString(K);
    Result := (Pos(' Top', S) > 0) Or (Pos(' Bottom', S) > 0);
End;

{ The kind on the other side of a pair, or -1 when the kind is single. }

Function MechKindPartner(K : Integer) : Integer;
Var
    S, Other : String;
    P, I : Integer;
Begin
    Result := -1;
    S := MechKindToString(K);
    If S = 'Unknown' Then Exit;

    P := Pos(' Top', S);
    If P > 0 Then
        Other := Copy(S, 1, P - 1) + ' Bottom'
    Else
    Begin
        P := Pos(' Bottom', S);
        If P = 0 Then Exit;
        Other := Copy(S, 1, P - 1) + ' Top';
    End;

    For I := 0 To 44 Do
        If MechKindToString(I) = Other Then
        Begin
            Result := I;
            Exit;
        End;
End;

{..............................................................................}
{ Layer PAIR kinds are a SECOND enum, not the layer kinds renumbered.          }
{                                                                              }
{ A paired concept is held by the pair, not by either layer: the pair carries  }
{ "Component Outline" while the two layers carry "Component Outline Top" and   }
{ "Component Outline Bottom". The ids differ as well, so a layer kind used as  }
{ a pair kind names a different concept. Writing the layer property leaves the }
{ LayerKindMapping stream empty, which is why a paired kind read back          }
{ unchanged however the layer write was attempted.                             }
{                                                                              }
{ There are no Top and Bottom entries here, and the numbering is its own.      }
{..............................................................................}

Function MechPairKindToString(K : Integer) : String;
Begin
    Result := 'Unknown';
    If K = 0  Then Result := 'Not Set';
    If K = 1  Then Result := 'Assembly';
    If K = 2  Then Result := 'Coating';
    If K = 3  Then Result := 'Component Center';
    If K = 4  Then Result := 'Component Outline';
    If K = 5  Then Result := 'Courtyard';
    If K = 6  Then Result := 'Designator';
    If K = 7  Then Result := 'Dimensions';
    If K = 8  Then Result := 'Glue Points';
    If K = 9  Then Result := 'Gold Plating';
    If K = 10 Then Result := 'Value';
    If K = 11 Then Result := '3D Body';
    { Via protection, IPC-4761. }
    If K = 15 Then Result := 'Tenting';
    If K = 16 Then Result := 'Covering';
    If K = 17 Then Result := 'Plugging';
End;

{ The pair kind that carries a paired layer kind.                              }
{                                                                              }
{ Matched on the name with the side suffix removed rather than through a       }
{ third table, so the two enums cannot drift apart here. The reference does    }
{ the same match but stops at 12, which silently drops Tenting, Covering and   }
{ Plugging; those are 15 to 17, so the search has to reach 17.                 }

Function MechPairKindFromLayerKind(K : Integer) : Integer;
Var
    S, Base : String;
    P, I : Integer;
Begin
    Result := -1;
    S := MechKindToString(K);
    If S = 'Unknown' Then Exit;

    P := Pos(' Top', S);
    If P = 0 Then P := Pos(' Bottom', S);
    If P = 0 Then Exit;
    Base := Copy(S, 1, P - 1);

    For I := 0 To 17 Do
        If MechPairKindToString(I) = Base Then
        Begin
            Result := I;
            Exit;
        End;
End;

{..............................................................................}
{ Property-write diagnostics, for BOTH property writers                       }
{                                                                              }
{ SetSchProperty and SetPCBProperty append here every time a property name    }
{ is not recognised or a write throws, so a modify can stop silently          }
{ swallowing "set=Description=..." style mis-spellings and names this build   }
{ does not write. The bridge is single-request, so a module-level buffer is   }
{ safe.                                                                        }
{                                                                              }
{ IT LIVES IN Utils BECAUSE THE PCB SIDE COULD NOT REACH IT. This started in  }
{ Generic.pas, which the build compiles AFTER PCBGeneric.pas, and DelphiScript}
{ has no forward declarations, so SetPCBProperty could not have called it     }
{ where it was. The schematic writer was fixed to report unwritten properties }
{ and the PCB writer was not, and the gap showed up as obj_modify answering   }
{ matched:2 for a polygon property it had never heard of.                     }
{                                                                              }
{ One buffer, both writers, so the next fix to one of them cannot leave the   }
{ other behind.                                                                }
{..............................................................................}

Var
    _PropertyDiagStr : String;
    _DeleteFaultStr : String;
    { Names of the parameters a delete matched and left in place because   }
    { Altium keeps them (a sheet system parameter), joined with a pipe.     }
    _DeleteKeptStr : String;
    { Schematic property writes that landed since the reset, so a modify }
    { whose every write was refused does not answer modified:true.       }
    _SchWritesLanded : Integer;

{ Buffer is a String, not a TStringList. DelphiScript drops class-method  }
{ visibility on TStringList declared at module scope (Undeclared          }
{ identifier: Count on `_Buf.Count`), and on TStringList returned by a    }
{ Function, even though the equivalent declared as a Function local works.}
{ A pipe-delimited String avoids the entire trap.                          }
{                                                                            }
{ Each record is "kind:propname"; records are joined with '|'.            }

Procedure ResetPropertyDiag(Dummy : Integer);
Begin
    _PropertyDiagStr := '';
    _DeleteFaultStr := '';
    _DeleteKeptStr := '';
    _SchWritesLanded := 0;
End;

Procedure NoteSchWriteLanded(Dummy : Integer);
Begin
    _SchWritesLanded := _SchWritesLanded + 1;
End;

Function SchWritesLanded(Dummy : Integer) : Integer;
Begin
    Result := _SchWritesLanded;
End;

{ Why a delete loop stopped early. The objects removed before it stopped are }
{ gone and counted; the reply must say both, or a caller reads the failure   }
{ as "nothing changed" and repeats a delete that already happened.           }
Procedure NoteDeleteFault(Msg : String);
Begin
    If _DeleteFaultStr = '' Then _DeleteFaultStr := Msg;
End;

{ A parameter the delete matched and did NOT remove, because Altium keeps   }
{ it. Recorded once per name, so a project-wide delete that meets Title on  }
{ every sheet names it once.                                                }
Procedure NoteDeleteKept(ParamName : String);
Var
    Entry : String;
Begin
    { A name that could not be read is still a parameter kept: say so. }
    Entry := ParamName;
    If Entry = '' Then Entry := '(unnamed)';
    If Pos('|' + Entry + '|', '|' + _DeleteKeptStr + '|') > 0 Then Exit;
    If _DeleteKeptStr = '' Then
        _DeleteKeptStr := Entry
    Else
        _DeleteKeptStr := _DeleteKeptStr + '|' + Entry;
End;

{ The kept names, joined with a comma and a space, or empty. }
Function DeleteKeptText(Dummy : Integer) : String;
Begin
    Result := StringReplace(_DeleteKeptStr, '|', ', ', -1);
End;

{ The kept names as a JSON array of strings. }
Function DeleteKeptJson(Dummy : Integer) : String;
Var
    Remaining, Entry : String;
    P, Count : Integer;
Begin
    Result := '[';
    Count := 0;
    Remaining := _DeleteKeptStr;
    While Length(Remaining) > 0 Do
    Begin
        P := Pos('|', Remaining);
        If P = 0 Then
        Begin
            Entry := Remaining;
            Remaining := '';
        End
        Else
        Begin
            Entry := Copy(Remaining, 1, P - 1);
            Remaining := Copy(Remaining, P + 1, Length(Remaining));
        End;
        If Count > 0 Then Result := Result + ',';
        Result := Result + '"' + EscapeJsonString(Entry) + '"';
        Inc(Count);
    End;
    Result := Result + ']';
End;

Procedure NotePropertyDiag(Kind : String; PropName : String);
{ Dedup so a 50-row modify with one bad prop name records it once, not 50x. }
Var
    Entry : String;
Begin
    Entry := Kind + ':' + PropName;
    { Bracket the buffer with '|' on both sides so a Pos check finds an      }
    { exact record (and not e.g. "unknown:Foo" matching inside "...Foobar"). }
    If Pos('|' + Entry + '|', '|' + _PropertyDiagStr + '|') > 0 Then Exit;
    If _PropertyDiagStr = '' Then
        _PropertyDiagStr := Entry
    Else
        _PropertyDiagStr := _PropertyDiagStr + '|' + Entry;
End;

Function RenderPropertyDiagJson(Dummy : Integer): String;
Var
    UJson, FJson, RJson, Remaining, Entry, Kind, Nm : String;
    UCount, FCount, RCount, P : Integer;
Begin
    UJson := '['; UCount := 0;
    FJson := '['; FCount := 0;
    { 'unreadable' was RECORDED AND THEN DROPPED. Only unknown and failed
      were rendered, so a property that exists but cannot be read on this
      object type came back as an empty string with nothing to say why.
      That is the same blank-versus-unreadable confusion the sheet-symbol
      text hit, and it hid the type refusals added for issue #22. }
    RJson := '['; RCount := 0;
    Remaining := _PropertyDiagStr;
    While Length(Remaining) > 0 Do
    Begin
        P := Pos('|', Remaining);
        If P = 0 Then
        Begin
            Entry := Remaining;
            Remaining := '';
        End
        Else
        Begin
            Entry := Copy(Remaining, 1, P - 1);
            Remaining := Copy(Remaining, P + 1, Length(Remaining));
        End;
        P := Pos(':', Entry);
        If P = 0 Then Continue;
        Kind := Copy(Entry, 1, P - 1);
        Nm := Copy(Entry, P + 1, Length(Entry));
        If Kind = 'unknown' Then
        Begin
            If UCount > 0 Then UJson := UJson + ',';
            UJson := UJson + '"' + EscapeJsonString(Nm) + '"';
            Inc(UCount);
        End
        Else If Kind = 'failed' Then
        Begin
            If FCount > 0 Then FJson := FJson + ',';
            FJson := FJson + '"' + EscapeJsonString(Nm) + '"';
            Inc(FCount);
        End
        Else If Kind = 'unreadable' Then
        Begin
            If RCount > 0 Then RJson := RJson + ',';
            RJson := RJson + '"' + EscapeJsonString(Nm) + '"';
            Inc(RCount);
        End;
    End;
    UJson := UJson + ']';
    FJson := FJson + ']';
    RJson := RJson + ']';
    Result := '{"unknown_count":' + IntToStr(UCount)
            + ',"unknown":' + UJson
            + ',"failed_count":' + IntToStr(FCount)
            + ',"failed":' + FJson
            + ',"unreadable_count":' + IntToStr(RCount)
            + ',"unreadable":' + RJson + '}';
End;

{ The tail every modify reply carries, so what was WRITTEN is reported      }
{ alongside what was matched.                                               }
{                                                                           }
{ MEASURED: obj_modify was asked to set a sheet symbol's FileName and       }
{ answered matched:1, saved:true three times over while writing nothing.    }
{ That property is readable and has no case in the writer, so every attempt }
{ was recorded here as an unknown name and then discarded, because only     }
{ batch_modify ever rendered this buffer. Nothing in the reply distinguished }
{ it from a real one, and an operator spent a session working around a      }
{ rename that had never happened.                                           }
{                                                                           }
{ matched counts what the FILTER selected. It says nothing about whether a  }
{ property write landed, so reporting it alone made a mis-spelled or        }
{ unsupported name indistinguishable from success.                          }
{                                                                           }
{ A delete whose filter met parameters Altium keeps names them in          }
{ kept_system_parameters, beside a fault if there was one, and is not a    }
{ success: the caller asked for something that did not happen.            }
Function ModifyOutcomeJson(Dummy : Integer): String;
Begin
    Result := ',"properties":' + RenderPropertyDiagJson(0);
    If _DeleteKeptStr <> '' Then
        Result := Result + ',"kept_system_parameters":' + DeleteKeptJson(0);
    If _DeleteFaultStr <> '' Then
    Begin
        Result := Result + ',"success":false,"partial":true,"delete_error":"'
            + EscapeJsonString(_DeleteFaultStr) + '","reason":"the delete '
            + 'stopped part way. matched counts the objects already removed; '
            + 'query again before repeating it."';
        Exit;
    End;
    If _DeleteKeptStr <> '' Then
    Begin
        Result := Result + ',"success":false,"reason":"the filter matched '
            + 'sheet system parameters, which are not removed: Altium keeps '
            + 'them and recreates a missing one on the next load with the '
            + 'value *, so a removal would only lose its value. '
            + 'kept_system_parameters names them; matched counts only the '
            + 'parameters removed. To change or clear one, set its Text with '
            + 'obj_modify."';
        Exit;
    End;
    If _PropertyDiagStr <> '' Then
        Result := Result + ',"success":false,"reason":"one or more properties '
            + 'were not written. properties.unknown lists names this build '
            + 'does not write, properties.failed lists writes that threw."'
    Else
        Result := Result + ',"success":true';
End;

{ UnitStamp_Utils - which build of Utils.pas Altium compiled; 'dev' here. }
{ PinShownOn - whether a placed component instance shows this pin. A      }
{ multi-part symbol placed as U2 part 1, 2 and 3 is three components that  }
{ each carry EVERY pin of the symbol, the other parts' pins hidden at this }
{ instance's positions. A pin belongs to the instance when its OwnerPartId }
{ is 0 (common to all parts) or the instance's CurrentPartID.              }
{ A symbol drawn two ways carries a set of pins for each display mode, and }
{ shows one; a mode that cannot be read keeps the pin.                     }
Function PinShownOn(Comp : ISch_Component; Pin : ISch_Pin) : Boolean;
Var
    Owner, PartId, ShownMode, PinMode : Integer;
Begin
    Owner := 0;
    PartId := 0;
    Try Owner := Pin.OwnerPartId; Except End;
    Try PartId := Comp.CurrentPartID; Except End;
    Result := (Owner = 0) Or (Owner = PartId);
    If Not Result Then Exit;
    ShownMode := 0;
    Try ShownMode := Comp.DisplayMode; Except ShownMode := 0; End;
    PinMode := ShownMode;
    Try PinMode := Pin.OwnerPartDisplayMode; Except PinMode := ShownMode; End;
    Result := PinMode = ShownMode;
End;

{ SchDocByPathLoading - the sheet at Path, loading it when it is a file   }
{ Altium has not opened yet. GetSchDocumentByPath alone answers Nil for a  }
{ project member that was never opened, which made a tool given a sheet's }
{ path fail whenever another document was in front. Client.OpenDocument   }
{ keeps the project membership (RunProcess Client:OpenDocument does not). }
Function SchDocByPathLoading(Path : String) : ISch_Document;
Begin
    Result := Nil;
    If Path = '' Then Exit;
    Try Result := SchServer.GetSchDocumentByPath(Path); Except Result := Nil; End;
    If Result <> Nil Then Exit;
    If Not FileExists(Path) Then Exit;
    Try Client.OpenDocument('SCH', Path); Except End;
    Try Result := SchServer.GetSchDocumentByPath(Path); Except Result := Nil; End;
End;

{..............................................................................}
{ Component values without a decimal point: the RKM code of IEC 60062.       }
{                                                                              }
{ A decimal point vanishes in a scaled font, a print or a scan ("4.7K" reads  }
{ "47K"), and a comma or a point means different things in different locales, }
{ which a design file does not record. So the value is written with a LETTER }
{ where the point would be: 4K7, 0R005, 2u2, 10uF, 2u2H, 3V3, 500mA, 0%1,     }
{ 2ppm5, 125C. Output is pure ASCII and locale-free; input is tolerant (4.7k, }
{ 4,7 kOhm, 10 000uF, 2.2uF, 0.1 uF, 3,3 V, 125 degC).                        }
{                                                                              }
{ NO ROUNDING and no floating point: a value is a digit string and a power of }
{ ten, the letters only move the point. 1K23456789012345678 comes back as it }
{ went in. A value travels as a plain decimal string ('0.0000022').           }
{                                                                              }
{ The letters are chosen so nothing reads two ways, even upper-cased:        }
{   ohm      R K M G; m is MEGA (no milli / micro: 0R005, 0R0005)            }
{   farad    p n u, F; no femto (an upper-cased f is the farad: 0p1)         }
{   henry    p n u m, H; M read as milli                                     }
{   volt / ampere  p n u m, V / A; M read as milli (no megavolts), k read    }
{            but never written (1500V)                                        }
{ The unit letter (R F H V A, % ppm C) decides the kind; without one, p / n  }
{ / u is a capacitor and G M m K an ohm value. The F is written only on a    }
{ whole number of p / n / u (10uF, but 2u2); the H, V and A always.          }
{                                                                              }
{ Every Vf function answers a TAB-separated record: 'OK' and its fields, or  }
{ 'ERR' and the message. No record, array or var parameter: the same text    }
{ runs under DelphiScript and Free Pascal.                                   }
{..............................................................................}

Function VfField(Rec : String; N : Integer) : String;
Var
    S : String;
    I, P : Integer;
Begin
    Result := '';
    S := Rec;
    For I := 1 To N Do
    Begin
        P := Pos(Chr(9), S);
        If P = 0 Then Exit;
        S := Copy(S, P + 1, Length(S));
    End;
    P := Pos(Chr(9), S);
    If P > 0 Then Result := Copy(S, 1, P - 1) Else Result := S;
End;

Function VfErr(Msg : String) : String;
Begin
    Result := 'ERR' + Chr(9) + Msg;
End;

Function VfIsDigit(C : String) : Boolean;
Begin
    Result := (Length(C) = 1) And (C >= '0') And (C <= '9');
End;

Function VfIsMult(C : String) : Boolean;
Begin
    Result := (Length(C) = 1) And (Pos(C, 'GgMmKkUuNnPp') > 0);
End;

{ The kind named by K (aliases, case ignored); '' when unknown. }
Function VfKind(K : String) : String;
Var
    U : String;
Begin
    U := UpperCase(Trim(K));
    Result := '';
    If (U = 'OHM') Or (U = 'R') Or (U = 'RES') Then Result := 'ohm'
    Else If (U = 'FARAD') Or (U = 'C') Or (U = 'F') Or (U = 'CAP') Then Result := 'farad'
    Else If (U = 'HENRY') Or (U = 'L') Or (U = 'H') Or (U = 'IND') Then Result := 'henry'
    Else If (U = 'VOLT') Or (U = 'V') Then Result := 'volt'
    Else If (U = 'AMPERE') Or (U = 'A') Or (U = 'AMP') Then Result := 'ampere'
    Else If (U = 'PERCENT') Or (U = '%') Then Result := 'percent'
    Else If U = 'PPM' Then Result := 'ppm'
    Else If (U = 'CELSIUS') Or (U = 'DEGC') Or (U = 'TEMP') Then Result := 'celsius';
End;

Function VfUnitOf(Kind : String) : String;
Begin
    Result := '';
    If Kind = 'ohm' Then Result := 'R'
    Else If Kind = 'farad' Then Result := 'F'
    Else If Kind = 'henry' Then Result := 'H'
    Else If Kind = 'volt' Then Result := 'V'
    Else If Kind = 'ampere' Then Result := 'A'
    Else If Kind = 'percent' Then Result := '%'
    Else If Kind = 'ppm' Then Result := 'ppm'
    Else If Kind = 'celsius' Then Result := 'C';
End;

Function VfKindOfUnit(UnitTok : String) : String;
Begin
    Result := '';
    If UnitTok = 'R' Then Result := 'ohm'
    Else If UnitTok = 'F' Then Result := 'farad'
    Else If UnitTok = 'H' Then Result := 'henry'
    Else If UnitTok = 'V' Then Result := 'volt'
    Else If UnitTok = 'A' Then Result := 'ampere'
    Else If UnitTok = '%' Then Result := 'percent'
    Else If UnitTok = 'ppm' Then Result := 'ppm'
    Else If UnitTok = 'C' Then Result := 'celsius';
End;

Function VfNegativeOk(Kind : String) : Boolean;
Begin
    Result := (Kind = 'volt') Or (Kind = 'ampere') Or (Kind = 'percent')
              Or (Kind = 'ppm') Or (Kind = 'celsius');
End;

{ Length of the unit token at S[I]: 3 for ppm, 1 for R F H V A C %, else 0. }
Function VfUnitLen(S : String; I : Integer) : Integer;
Var
    C : String;
Begin
    Result := 0;
    If LowerCase(Copy(S, I, 3)) = 'ppm' Then
    Begin
        Result := 3;
        Exit;
    End;
    C := UpperCase(Copy(S, I, 1));
    If (Length(C) = 1) And (Pos(C, 'RFHVAC%') > 0) Then Result := 1;
End;

Function VfUnitTok(S : String; I : Integer) : String;
Begin
    If VfUnitLen(S, I) = 3 Then Result := 'ppm'
    Else Result := UpperCase(Copy(S, I, 1));
End;

{ Power of ten of multiplier M for Kind; 99 when it is not one there. }
Function VfMultPower(Kind, M : String) : Integer;
Begin
    Result := 99;
    If Kind = 'ohm' Then
    Begin
        If (M = 'G') Or (M = 'g') Then Result := 9
        Else If (M = 'M') Or (M = 'm') Then Result := 6
        Else If (M = 'K') Or (M = 'k') Then Result := 3;
    End
    Else If (Kind = 'farad') Or (Kind = 'henry') Or (Kind = 'volt') Or (Kind = 'ampere') Then
    Begin
        If (M = 'u') Or (M = 'U') Then Result := -6
        Else If (M = 'n') Or (M = 'N') Then Result := -9
        Else If (M = 'p') Or (M = 'P') Then Result := -12
        Else If (Kind <> 'farad') And ((M = 'm') Or (M = 'M')) Then Result := -3
        Else If ((Kind = 'volt') Or (Kind = 'ampere')) And ((M = 'k') Or (M = 'K')) Then Result := 3;
    End;
End;

Function VfLetterPower(L : String) : Integer;
Begin
    Result := 0;
    If L = 'G' Then Result := 9
    Else If L = 'M' Then Result := 6
    Else If L = 'K' Then Result := 3
    Else If L = 'm' Then Result := -3
    Else If L = 'u' Then Result := -6
    Else If L = 'n' Then Result := -9
    Else If L = 'p' Then Result := -12;
End;

{ The output letter for a value whose leading digit is at 10^Mag. }
Function VfOutLetter(Kind : String; Mag : Integer) : String;
Begin
    If Kind = 'ohm' Then
    Begin
        If Mag >= 9 Then Result := 'G'
        Else If Mag >= 6 Then Result := 'M'
        Else If Mag >= 3 Then Result := 'K'
        Else Result := 'R';
    End
    Else If Kind = 'farad' Then
    Begin
        If Mag >= 0 Then Result := 'F'
        Else If Mag >= -6 Then Result := 'u'
        Else If Mag >= -9 Then Result := 'n'
        Else Result := 'p';
    End
    Else If (Kind = 'henry') Or (Kind = 'volt') Or (Kind = 'ampere') Then
    Begin
        If Mag >= 0 Then Result := VfUnitOf(Kind)
        Else If Mag >= -3 Then Result := 'm'
        Else If Mag >= -6 Then Result := 'u'
        Else If Mag >= -9 Then Result := 'n'
        Else Result := 'p';
    End
    Else Result := VfUnitOf(Kind);
End;

Function VfZeros(N : Integer) : String;
Var
    I : Integer;
Begin
    Result := '';
    For I := 1 To N Do Result := Result + '0';
End;

{ D (digits) x 10^E as a plain decimal string, no exponent; D has no      }
{ leading or trailing zeros except '0' itself.                             }
Function VfPlain(D : String; E : Integer) : String;
Var
    P : Integer;
Begin
    If D = '0' Then
    Begin
        Result := '0';
        Exit;
    End;
    If E >= 0 Then
    Begin
        Result := D + VfZeros(E);
        Exit;
    End;
    P := Length(D) + E;
    If P <= 0 Then Result := '0.' + VfZeros(-P) + D
    Else Result := Copy(D, 1, P) + '.' + Copy(D, P + 1, Length(D));
End;

{ Digits and exponent in canonical form: 'OK' D E (no leading / trailing zeros). }
Function VfCanon(D : String; E : Integer) : String;
Begin
    While (Length(D) > 1) And (Copy(D, 1, 1) = '0') Do D := Copy(D, 2, Length(D));
    If D = '' Then D := '0';
    While (Length(D) > 1) And (Copy(D, Length(D), 1) = '0') Do
    Begin
        D := Copy(D, 1, Length(D) - 1);
        Inc(E);
    End;
    If D = '0' Then E := 0;
    Result := 'OK' + Chr(9) + D + Chr(9) + IntToStr(E);
End;

{ VfToString - Kind and a plain decimal ('-0.0000022', '1e3') -> 'OK' text. }
Function VfToString(Kind, ValueText : String) : String;
Var
    K, S, C, Whole, Frac, ExpS, D, Letter, Plain, UnitO, Sign, Rec : String;
    I, N, E, Mag, PointPos : Integer;
    Neg : Boolean;
Begin
    K := VfKind(Kind);
    If K = '' Then
    Begin
        Result := VfErr('unknown kind ' + Kind);
        Exit;
    End;
    S := Trim(ValueText);
    N := Length(S);
    I := 1;
    Neg := False;
    If (Copy(S, 1, 1) = '-') Or (Copy(S, 1, 1) = '+') Then
    Begin
        Neg := Copy(S, 1, 1) = '-';
        I := 2;
    End;
    Whole := '';
    While VfIsDigit(Copy(S, I, 1)) Do
    Begin
        Whole := Whole + Copy(S, I, 1);
        Inc(I);
    End;
    Frac := '';
    If Copy(S, I, 1) = '.' Then
    Begin
        Inc(I);
        While VfIsDigit(Copy(S, I, 1)) Do
        Begin
            Frac := Frac + Copy(S, I, 1);
            Inc(I);
        End;
    End;
    ExpS := '';
    C := Copy(S, I, 1);
    If ((C = 'e') Or (C = 'E')) And (Whole + Frac <> '') Then
    Begin
        Inc(I);
        If (Copy(S, I, 1) = '-') Or (Copy(S, I, 1) = '+') Then
        Begin
            If Copy(S, I, 1) = '-' Then ExpS := '-';
            Inc(I);
        End;
        If Not VfIsDigit(Copy(S, I, 1)) Then I := N + 2;   { no digits: refused below }
        While VfIsDigit(Copy(S, I, 1)) Do
        Begin
            ExpS := ExpS + Copy(S, I, 1);
            Inc(I);
        End;
    End;
    If (Whole + Frac = '') Or (I <> N + 1) Then
    Begin
        Result := VfErr('not a number: ' + ValueText);
        Exit;
    End;
    E := 0;
    If ExpS <> '' Then E := StrToInt(ExpS);
    Rec := VfCanon(Whole + Frac, E - Length(Frac));
    D := VfField(Rec, 1);
    E := StrToInt(VfField(Rec, 2));
    If Neg And (D <> '0') And (Not VfNegativeOk(K)) Then
    Begin
        Result := VfErr('negative ' + K + ' value');
        Exit;
    End;
    UnitO := VfUnitOf(K);
    If D = '0' Then
    Begin
        Result := 'OK' + Chr(9) + '0' + UnitO;
        Exit;
    End;
    Sign := '';
    If Neg Then Sign := '-';
    Mag := Length(D) + E - 1;
    Letter := VfOutLetter(K, Mag);
    Plain := VfPlain(D, E - VfLetterPower(Letter));
    PointPos := Pos('.', Plain);
    If PointPos > 0 Then
    Begin
        Whole := Copy(Plain, 1, PointPos - 1);
        Frac := Copy(Plain, PointPos + 1, Length(Plain));
    End
    Else
    Begin
        Whole := Plain;
        Frac := '';
    End;
    If K = 'ohm' Then Result := Sign + Whole + Letter + Frac             { 10R 1K5 0R005 }
    Else If Letter = UnitO Then Result := Sign + Whole + UnitO + Frac    { 3V3 2F2 0%1 }
    Else If K = 'farad' Then
    Begin
        If Frac = '' Then Result := Sign + Whole + Letter + 'F'           { 10uF }
        Else Result := Sign + Whole + Letter + Frac;                      { 2u2 }
    End
    Else Result := Sign + Whole + Letter + Frac + UnitO;                 { 2u2H 500mV }
    Result := 'OK' + Chr(9) + Result;
End;

{ Text with the case-insensitive word W replaced by Rep everywhere. }
Function VfReplaceWord(S, W, Rep : String) : String;
Var
    Rest : String;
    P : Integer;
Begin
    Result := '';
    Rest := S;
    P := Pos(W, LowerCase(Rest));
    While P > 0 Do
    Begin
        Result := Result + Copy(Rest, 1, P - 1) + Rep;
        Rest := Copy(Rest, P + Length(W), Length(Rest));
        P := Pos(W, LowerCase(Rest));
    End;
    Result := Result + Rest;
End;

{ Grouping characters out, symbols and words to the letters the grammar knows. }
Function VfNormalise(Text : String) : String;
Var
    S, C : String;
    I, O : Integer;
Begin
    S := '';
    For I := 1 To Length(Text) Do
    Begin
        C := Copy(Text, I, 1);
        O := Ord(Text[I]);
        If (O = 160) Or (O = $202F) Or (O = $2009) Or (O = $2007)
           Or (C = '''') Or (C = '_') Or (O = 176) Or (O = 186) Then
            S := S                     { digit grouping and degree signs: dropped }
        Else If (O = 181) Or (O = $3BC) Then S := S + 'u'                    { micro }
        Else If (O = $3A9) Or (O = $2126) Then S := S + 'R'                  { ohm }
        Else If (O = $2212) Or (O = $2013) Then S := S + '-'                 { minus }
        Else If O = 9 Then S := S + ' '
        Else S := S + C;
    End;
    S := VfReplaceWord(S, 'ohms', 'R');
    S := VfReplaceWord(S, 'ohm', 'R');
    S := VfReplaceWord(S, 'farads', 'F');
    S := VfReplaceWord(S, 'farad', 'F');
    S := VfReplaceWord(S, 'henries', 'H');
    S := VfReplaceWord(S, 'henrys', 'H');
    S := VfReplaceWord(S, 'henry', 'H');
    S := VfReplaceWord(S, 'volts', 'V');
    S := VfReplaceWord(S, 'volt', 'V');
    S := VfReplaceWord(S, 'amperes', 'A');
    S := VfReplaceWord(S, 'ampere', 'A');
    S := VfReplaceWord(S, 'amps', 'A');
    S := VfReplaceWord(S, 'amp', 'A');
    S := VfReplaceWord(S, 'mfd', 'uF');
    S := VfReplaceWord(S, 'meg', 'M');
    S := VfReplaceWord(S, 'degc', 'C');
    S := VfReplaceWord(S, 'deg', '');
    S := VfReplaceWord(S, 'percent', '%');
    Result := Trim(S);
End;

{ Whether the word after a space is nothing but value letters, so the     }
{ space joins it to the number ("10 uF", "4.7 kR", "2u2 H"); a word like   }
{ "Vishay" is not. UnitOnly: just a unit (after a letter point).          }
Function VfLetterWord(W : String; UnitOnly : Boolean) : Boolean;
Var
    I, N : Integer;
Begin
    Result := False;
    N := Length(W);
    If N = 0 Then Exit;
    I := 1;
    If UnitOnly Then
    Begin
        If VfUnitLen(W, 1) = 0 Then Exit;
        I := 1 + VfUnitLen(W, 1);
    End
    Else
    Begin
        If VfIsDigit(Copy(W, 1, 1)) Then Exit;
        If VfIsMult(Copy(W, 1, 1)) And (VfUnitLen(W, 1) <> 3) Then Inc(I);
        I := I + VfUnitLen(W, I);
        While VfIsDigit(Copy(W, I, 1)) Do Inc(I);
        I := I + VfUnitLen(W, I);
    End;
    If Copy(W, I, 1) = '/' Then I := N + 1;     { 50 ppm/C }
    Result := I > N;
End;

Function VfSkipSpace(S : String; K : Integer; UnitOnly : Boolean) : Integer;
Var
    K2, P : Integer;
    W : String;
Begin
    Result := K;
    If Copy(S, K, 1) <> ' ' Then Exit;
    K2 := K;
    While Copy(S, K2, 1) = ' ' Do Inc(K2);
    W := Copy(S, K2, Length(S));
    P := Pos(' ', W);
    If P > 0 Then W := Copy(W, 1, P - 1);
    If VfLetterWord(W, UnitOnly) Then Result := K2;
End;

{ VfScan - the normalised text left to right: sign, number, exponent,     }
{ multiplier, letter-point digits, unit; the rest. A value that runs on   }
{ into digits, separators or letters it cannot use is malformed.          }
{ 'OK' sign num exp mult digits unit rest                                 }
Function VfScan(S, Text : String) : String;
Var
    I, J, N, L : Integer;
    Sign, Num, Ex, Mult, Digits, UnitTok, Rest, C, Raw : String;
    Go : Boolean;
Begin
    N := Length(S);
    I := 1;
    Sign := '';
    If (Copy(S, 1, 1) = '+') Or (Copy(S, 1, 1) = '-') Then
    Begin
        Sign := Copy(S, 1, 1);
        I := 2;
    End;
    J := I;
    Go := True;
    While Go And (J <= N) Do
    Begin
        C := Copy(S, J, 1);
        If VfIsDigit(C) Or (C = '.') Or (C = ',') Then Inc(J)
        Else If (C = ' ') And (J > I) And VfIsDigit(Copy(S, J - 1, 1))
                And VfIsDigit(Copy(S, J + 1, 1)) And VfIsDigit(Copy(S, J + 2, 1))
                And VfIsDigit(Copy(S, J + 3, 1)) And (Not VfIsDigit(Copy(S, J + 4, 1)))
                And (Pos('.', Copy(S, I, J - I)) = 0) And (Pos(',', Copy(S, I, J - I)) = 0) Then
            Inc(J)                                            { 10 000uF }
        Else Go := False;
    End;
    Raw := Copy(S, I, J - I);
    Num := '';
    For L := 1 To Length(Raw) Do
        If Copy(Raw, L, 1) <> ' ' Then Num := Num + Copy(Raw, L, 1);
    I := J;
    Ex := '';
    C := Copy(S, I, 1);
    If (Num <> '') And ((C = 'e') Or (C = 'E')) Then
    Begin
        J := I + 1;
        If (Copy(S, J, 1) = '-') Or (Copy(S, J, 1) = '+') Then Inc(J);
        If VfIsDigit(Copy(S, J, 1)) Then
        Begin
            While VfIsDigit(Copy(S, J, 1)) Do Inc(J);
            Ex := Copy(S, I + 1, J - I - 1);
            If Copy(Ex, 1, 1) = '+' Then Ex := Copy(Ex, 2, Length(Ex));
            I := J;
        End;
    End;
    If (Num <> '') Or (Ex <> '') Then I := VfSkipSpace(S, I, False);
    Mult := '';
    UnitTok := '';
    Digits := '';
    L := VfUnitLen(S, I);
    If L > 0 Then
    Begin
        UnitTok := VfUnitTok(S, I);
        I := I + L;
    End
    Else If VfIsMult(Copy(S, I, 1)) Then
    Begin
        Mult := Copy(S, I, 1);
        Inc(I);
        L := VfUnitLen(S, I);
        If L > 0 Then
        Begin
            UnitTok := VfUnitTok(S, I);
            I := I + L;
        End;
    End;
    If (Mult <> '') Or (UnitTok <> '') Then
    Begin
        J := I;
        While VfIsDigit(Copy(S, J, 1)) Do Inc(J);
        If J > I Then
        Begin
            Digits := Copy(S, I, J - I);
            I := J;
            If UnitTok = '' Then
            Begin
                I := VfSkipSpace(S, I, True);                 { 2u2 H }
                L := VfUnitLen(S, I);
                If L > 0 Then
                Begin
                    UnitTok := VfUnitTok(S, I);               { 2u2F 1m5V 4k7R }
                    I := I + L;
                End;
            End;
        End;
    End;
    Rest := Copy(S, I, Length(S));
    If (Rest <> '') And (Copy(Rest, 1, 1) <> ' ') Then
    Begin
        C := Copy(Rest, 1, 1);
        If VfIsDigit(C) Or (C = '.') Or (C = ',') Or VfIsMult(C) Or (VfUnitLen(Rest, 1) > 0) Then
        Begin
            Result := VfErr('malformed value ' + Text + ' (at ' + Rest + ')');
            Exit;
        End;
    End;
    Rest := Trim(Rest);
    Result := 'OK' + Chr(9) + Sign + Chr(9) + Num + Chr(9) + Ex + Chr(9) + Mult
              + Chr(9) + Digits + Chr(9) + UnitTok + Chr(9) + Rest;
End;

Function VfLastPos(C, S : String) : Integer;
Var
    I : Integer;
Begin
    Result := 0;
    For I := 1 To Length(S) Do
        If Copy(S, I, 1) = C Then Result := I;
End;

Function VfCount(C, S : String) : Integer;
Var
    I : Integer;
Begin
    Result := 0;
    For I := 1 To Length(S) Do
        If Copy(S, I, 1) = C Then Inc(Result);
End;

{ VfNumber - digits with '.' and ',' -> 'OK' whole frac note, deciding which }
{ is the decimal point: both present, the last; one used twice or more,     }
{ grouping; once with exactly three digits after and one to three (not 0)  }
{ before, ambiguous: Sep (the source's decimal separator) decides.          }
Function VfNumber(Num, Sep : String; LetterPoint : Boolean) : String;
Var
    Dots, Commas, P, I : Integer;
    Point, SepC, Head, Tail, Frac, Note, Whole, Group, C : String;
    Grouped : Boolean;
Begin
    Dots := VfCount('.', Num);
    Commas := VfCount(',', Num);
    Point := '';
    Note := '';
    If (Dots > 0) And (Commas > 0) Then
    Begin
        If VfLastPos('.', Num) > VfLastPos(',', Num) Then Point := '.' Else Point := ',';
    End
    Else If Dots + Commas = 1 Then
    Begin
        If Dots = 1 Then SepC := '.' Else SepC := ',';
        P := Pos(SepC, Num);
        Head := Copy(Num, 1, P - 1);
        Tail := Copy(Num, P + 1, Length(Num));
        Grouped := (Length(Tail) = 3) And (Length(Head) >= 1) And (Length(Head) <= 3) And (Head <> '0');
        If Not Grouped Then Point := SepC
        Else If LetterPoint Then Point := ''
        Else If Sep = SepC Then
        Begin
            Point := SepC;
            Note := '''' + Num + ''' read with ''' + SepC + ''' as the decimal point';
        End
        Else Note := '''' + Num + ''' read with ''' + SepC + ''' as thousands grouping';
    End;
    If LetterPoint And (Point <> '') Then
    Begin
        Result := VfErr('decimal point and letter point together: ' + Num);
        Exit;
    End;
    If Point <> '' Then
    Begin
        P := Pos(Point, Num);
        Head := Copy(Num, 1, P - 1);
        Frac := Copy(Num, P + 1, Length(Num));
    End
    Else
    Begin
        Head := Num;
        Frac := '';
    End;
    If (Pos('.', Frac) > 0) Or (Pos(',', Frac) > 0) Then
    Begin
        Result := VfErr('malformed value: separator after the point in ' + Num);
        Exit;
    End;
    { the whole part: groups of three after the first, the first one to three }
    Whole := '';
    Group := '';
    P := 0;
    For I := 1 To Length(Head) + 1 Do
    Begin
        C := Copy(Head, I, 1);
        If (C = '.') Or (C = ',') Or (I > Length(Head)) Then
        Begin
            If ((P = 0) And (Length(Group) > 3) And (I <= Length(Head)))
               Or ((P = 0) And (I <= Length(Head)) And (Length(Group) < 1))
               Or ((P > 0) And (Length(Group) <> 3)) Then
            Begin
                Result := VfErr('malformed value: bad grouping in ' + Num);
                Exit;
            End;
            Whole := Whole + Group;
            Group := '';
            Inc(P);
        End
        Else Group := Group + C;
    End;
    Result := 'OK' + Chr(9) + Whole + Chr(9) + Frac + Chr(9) + Note;
End;

Function VfAddNote(Notes, Note : String) : String;
Begin
    If Note = '' Then Result := Notes
    Else If Notes = '' Then Result := Note
    Else Result := Notes + Chr(10) + Note;
End;

{ VfParse - Text -> 'OK' kind value rest notes (notes LF-separated).      }
{ Kind ('' = from the text) takes precedence; a unit in the text that     }
{ contradicts it is a note, the value is still read. Sep is the decimal   }
{ separator of the SOURCE ('.' or ','); '' = this machine's.              }
Function VfParse(Text, Kind, Sep : String) : String;
Var
    K, S, Rec, Sign, Num, Ex, Mult, Digits, UnitTok, Rest : String;
    Notes, Found, KRead, Whole, Frac, D, Final : String;
    Power, P, I, E : Integer;
    HasDigit : Boolean;
Begin
    K := '';
    If Trim(Kind) <> '' Then
    Begin
        K := VfKind(Kind);
        If K = '' Then
        Begin
            Result := VfErr('unknown kind ' + Kind);
            Exit;
        End;
    End;
    If Sep = '' Then Sep := DecimalSeparator;
    S := VfNormalise(Text);
    Rec := VfScan(S, Text);
    If VfField(Rec, 0) <> 'OK' Then
    Begin
        Result := Rec;
        Exit;
    End;
    Sign := VfField(Rec, 1);
    Num := VfField(Rec, 2);
    Ex := VfField(Rec, 3);
    Mult := VfField(Rec, 4);
    Digits := VfField(Rec, 5);
    UnitTok := VfField(Rec, 6);
    Rest := VfField(Rec, 7);
    Notes := '';
    If Rest <> '' Then Notes := VfAddNote(Notes, 'ignored after the value: ' + Rest);
    HasDigit := False;
    For I := 1 To Length(Num) Do
        If VfIsDigit(Copy(Num, I, 1)) Then HasDigit := True;
    If (Not HasDigit) And (Digits = '') Then
    Begin
        Result := VfErr('not a value: ' + Text);
        Exit;
    End;
    If (Ex <> '') And ((Mult <> '') Or (Digits <> '')) Then
    Begin
        Result := VfErr('malformed value: exponent and letter together: ' + Text);
        Exit;
    End;
    Found := VfKindOfUnit(UnitTok);
    If (Found = '') And (Mult <> '') Then
    Begin
        If Pos(Mult, 'UuNnPp') > 0 Then Found := 'farad' Else Found := 'ohm';
    End;
    If (K <> '') And (Found <> '') And (Found <> K) Then
        Notes := VfAddNote(Notes, Text + ' reads as ' + Found + '; taken as ' + K + ' as asked');
    KRead := Found;
    If KRead = '' Then KRead := K;
    Power := 0;
    If Mult <> '' Then
    Begin
        P := VfMultPower(KRead, Mult);
        If P = 99 Then
        Begin
            If (KRead = 'ohm') And ((Mult = 'u') Or (Mult = 'U')) Then
                Result := VfErr('micro is not used for ohms: write 0R0005')
            Else If (KRead = 'farad') And (Mult = 'm') Then
                Result := VfErr('milli is not used for farads: write 1000uF')
            Else If (KRead = 'farad') And (Mult = 'M') Then
                Result := VfErr('M is not used for farads: write 1000uF')
            Else
                Result := VfErr('''' + Mult + ''' is not a multiplier for ' + KRead + ': ' + Text);
            Exit;
        End;
        Power := P;
        If (P = 3) And ((KRead = 'volt') Or (KRead = 'ampere')) Then
            Notes := VfAddNote(Notes, 'kilo read; written out in full');
    End;
    Rec := VfNumber(Num, Sep, Digits <> '');
    If VfField(Rec, 0) <> 'OK' Then
    Begin
        Result := Rec;
        Exit;
    End;
    Whole := VfField(Rec, 1);
    Frac := VfField(Rec, 2);
    Notes := VfAddNote(Notes, VfField(Rec, 3));
    If Frac = '' Then Frac := Digits;
    E := 0;
    If Ex <> '' Then E := StrToInt(Ex);
    Power := Power + E - Length(Frac);
    Rec := VfCanon(Whole + Frac, Power);
    D := VfField(Rec, 1);
    Power := StrToInt(VfField(Rec, 2));
    Final := K;
    If Final = '' Then Final := Found;
    If (Sign = '-') And (D <> '0') And (Final <> '') And (Not VfNegativeOk(Final)) Then
    Begin
        Result := VfErr('negative ' + Final + ' value: ' + Text);
        Exit;
    End;
    If (Sign = '-') And (D <> '0') Then D := '-' + VfPlain(D, Power)
    Else D := VfPlain(D, Power);
    Result := 'OK' + Chr(9) + Final + Chr(9) + D + Chr(9) + Rest + Chr(9) + Notes;
End;

{ VfCleanup - a malformed value string made proper: 'OK' text kind value  }
{ rest notes. The digits are carried over as they stand; nothing rounds.  }
Function VfCleanup(Text, Kind, Sep : String) : String;
Var
    Rec, TextRec : String;
Begin
    Rec := VfParse(Text, Kind, Sep);
    If VfField(Rec, 0) <> 'OK' Then
    Begin
        Result := Rec;
        Exit;
    End;
    If VfField(Rec, 1) = '' Then
    Begin
        Result := VfErr('kind unknown for ' + Text + ': pass kind');
        Exit;
    End;
    TextRec := VfToString(VfField(Rec, 1), VfField(Rec, 2));
    If VfField(TextRec, 0) <> 'OK' Then
    Begin
        Result := TextRec;
        Exit;
    End;
    Result := 'OK' + Chr(9) + VfField(TextRec, 1) + Chr(9) + VfField(Rec, 1) + Chr(9)
              + VfField(Rec, 2) + Chr(9) + VfField(Rec, 3) + Chr(9) + VfField(Rec, 4);
End;

{ A schematic or board component's Component Type by the name obj_modify }
{ takes, '' if unknown. Here, ahead of the PCB and schematic units.        }
Function ComponentKindName(Kind : Integer) : String;
Begin
    Result := '';
    If Kind = eComponentKind_Standard Then Result := 'standard'
    Else If Kind = eComponentKind_Mechanical Then Result := 'mechanical'
    Else If Kind = eComponentKind_Graphical Then Result := 'graphical'
    Else If Kind = eComponentKind_NetTie_BOM Then Result := 'net_tie_bom'
    Else If Kind = eComponentKind_NetTie_NoBOM Then Result := 'net_tie_no_bom'
    Else If Kind = eComponentKind_Standard_NoBOM Then Result := 'standard_no_bom'
    Else If Kind = eComponentKind_Jumper Then Result := 'jumper';
End;

{ The Component Type a name stands for, -1 for a name that is none. }
Function ComponentKindOf(Name : String) : Integer;
Var
    N : String;
Begin
    N := LowerCase(Trim(Name));
    Result := -1;
    If N = 'standard' Then Result := eComponentKind_Standard
    Else If N = 'mechanical' Then Result := eComponentKind_Mechanical
    Else If N = 'graphical' Then Result := eComponentKind_Graphical
    Else If N = 'net_tie_bom' Then Result := eComponentKind_NetTie_BOM
    Else If N = 'net_tie_no_bom' Then Result := eComponentKind_NetTie_NoBOM
    Else If N = 'standard_no_bom' Then Result := eComponentKind_Standard_NoBOM
    Else If N = 'jumper' Then Result := eComponentKind_Jumper;
End;

{ Normalize a schematic TCoordRect into ordered mil bounds. Returns False when  }
{ the box is degenerate (zero width and zero height, e.g. an unmeasured label). }
Function SchNormalizeRectMils(BR : TCoordRect; Var X1, Y1, X2, Y2 : Double) : Boolean;
Var
    Tmp : Double;
Begin
    X1 := CoordToMilsF(BR.X1);
    Y1 := CoordToMilsF(BR.Y1);
    X2 := CoordToMilsF(BR.X2);
    Y2 := CoordToMilsF(BR.Y2);
    If X2 < X1 Then
    Begin
        Tmp := X1;
        X1 := X2;
        X2 := Tmp;
    End;
    If Y2 < Y1 Then
    Begin
        Tmp := Y1;
        Y1 := Y2;
        Y2 := Tmp;
    End;
    Result := (X2 > X1) Or (Y2 > Y1);
End;

{ Strip delimiters used by VisibleLabels so parameter text cannot break parsing. }
Function SchSanitizeLabelToken(S : String; StripColon : Boolean) : String;
Var
    I : Integer;
    Ch : String;
Begin
    Result := '';
    For I := 1 To Length(S) Do
    Begin
        Ch := Copy(S, I, 1);
        If (Ch = '|') Or (Ch = '@') Or (Ch = Chr(13)) Or (Ch = Chr(10))
            Or (StripColon And (Ch = ':')) Then
            Result := Result + ' '
        Else
            Result := Result + Ch;
    End;
    Result := Trim(Result);
End;

{ Record one visible schematic label box into the union bbox, JSON array, and  }
{ compact VisibleLabels pipe-separated string.                                 }
Procedure SchAppendVisibleLabelBox(KindName, LabelText : String; BR : TCoordRect;
    Var HasVis : Boolean; Var VX1, VY1, VX2, VY2 : Double;
    Var LabelsJson, LabelsStr : String);
Var
    LX1, LY1, LX2, LY2 : Double;
    Entry, CleanName, CleanText : String;
Begin
    If Trim(LabelText) = '' Then Exit;
    If Not SchNormalizeRectMils(BR, LX1, LY1, LX2, LY2) Then Exit;
    If Not HasVis Then
    Begin
        VX1 := LX1;
        VY1 := LY1;
        VX2 := LX2;
        VY2 := LY2;
        HasVis := True;
    End
    Else
    Begin
        If LX1 < VX1 Then VX1 := LX1;
        If LY1 < VY1 Then VY1 := LY1;
        If LX2 > VX2 Then VX2 := LX2;
        If LY2 > VY2 Then VY2 := LY2;
    End;
    Entry := '{"name":"' + EscapeJsonString(KindName)
        + '","text":"' + EscapeJsonString(LabelText)
        + '","x1":' + FloatToJsonStr(LX1)
        + ',"y1":' + FloatToJsonStr(LY1)
        + ',"x2":' + FloatToJsonStr(LX2)
        + ',"y2":' + FloatToJsonStr(LY2) + '}';
    If LabelsJson <> '' Then LabelsJson := LabelsJson + ',';
    LabelsJson := LabelsJson + Entry;

    CleanName := SchSanitizeLabelToken(KindName, True);
    CleanText := SchSanitizeLabelToken(LabelText, False);
    If CleanName = '' Then CleanName := 'Parameter';
    If CleanText <> '' Then
    Begin
        If LabelsStr <> '' Then LabelsStr := LabelsStr + '|';
        LabelsStr := LabelsStr + CleanName + ':' + CleanText + '@'
            + FloatToJsonStr(LX1) + ',' + FloatToJsonStr(LY1) + ','
            + FloatToJsonStr(LX2) + ',' + FloatToJsonStr(LY2);
    End;
End;

{ Walk a schematic component's body bounding box plus its visible Designator,  }
{ Comment and Parameter bounding boxes. ISch_Component.BoundingRectangle only  }
{ covers symbol graphics and pins, excluding Designator, Comment and visible   }
{ child parameters.                                                            }
Procedure SchCollectComponentVisuals(Comp : ISch_Component;
    Var HasBody : Boolean; Var BX1, BY1, BX2, BY2 : Double;
    Var HasVis : Boolean; Var VX1, VY1, VX2, VY2 : Double;
    Var LabelsJson, LabelsStr : String);
Var
    BR : TCoordRect;
    Desig, Comm, Param : ISch_Parameter;
    ParamIter : ISch_Iterator;
    IsHid, SeenComment : Boolean;
    PName, PText : String;
Begin
    HasBody := False;
    HasVis := False;
    BX1 := 0; BY1 := 0; BX2 := 0; BY2 := 0;
    VX1 := 0; VY1 := 0; VX2 := 0; VY2 := 0;
    LabelsJson := '';
    LabelsStr := '';
    If Comp = Nil Then Exit;

    Try
        BR := Comp.BoundingRectangle;
        If SchNormalizeRectMils(BR, BX1, BY1, BX2, BY2) Then
        Begin
            HasBody := True;
            VX1 := BX1; VY1 := BY1; VX2 := BX2; VY2 := BY2;
            HasVis := True;
        End;
    Except End;

    { Designator }
    Desig := Nil;
    Try Desig := Comp.Designator; Except Desig := Nil; End;
    If Desig <> Nil Then
    Begin
        IsHid := False;
        PText := '';
        Try IsHid := Desig.IsHidden; Except IsHid := False; End;
        Try PText := Desig.Text; Except PText := ''; End;
        If (Not IsHid) And (Trim(PText) <> '') Then
        Begin
            Try
                BR := Desig.BoundingRectangle;
                SchAppendVisibleLabelBox('Designator', PText, BR,
                    HasVis, VX1, VY1, VX2, VY2, LabelsJson, LabelsStr);
            Except End;
        End;
    End;

    { Comment }
    SeenComment := False;
    Comm := Nil;
    Try Comm := Comp.Comment; Except Comm := Nil; End;
    If Comm <> Nil Then
    Begin
        SeenComment := True;
        IsHid := False;
        PText := '';
        Try IsHid := Comm.IsHidden; Except IsHid := False; End;
        Try PText := Comm.Text; Except PText := ''; End;
        If (Not IsHid) And (Trim(PText) <> '') Then
        Begin
            Try
                BR := Comm.BoundingRectangle;
                SchAppendVisibleLabelBox('Comment', PText, BR,
                    HasVis, VX1, VY1, VX2, VY2, LabelsJson, LabelsStr);
            Except End;
        End;
    End;

    { Other visible child parameters (skip Comment if already inspected above) }
    ParamIter := Nil;
    Try ParamIter := Comp.SchIterator_Create; Except ParamIter := Nil; End;
    If ParamIter <> Nil Then
    Begin
        Try
            ParamIter.AddFilter_ObjectSet(MkSet(eParameter));
            ParamIter.SetState_IterationDepth(eIterateFirstLevel);
            Param := ParamIter.FirstSchObject;
            While Param <> Nil Do
            Begin
                IsHid := False;
                PName := '';
                PText := '';
                Try IsHid := Param.IsHidden; Except IsHid := False; End;
                Try PName := Param.Name; Except PName := ''; End;
                Try PText := Param.Text; Except PText := ''; End;
                If (Not IsHid) And (Trim(PText) <> '')
                    And (Not (SeenComment And SameText(PName, 'Comment'))) Then
                Begin
                    If Trim(PName) = '' Then PName := 'Parameter';
                    Try
                        BR := Param.BoundingRectangle;
                        SchAppendVisibleLabelBox(PName, PText, BR,
                            HasVis, VX1, VY1, VX2, VY2, LabelsJson, LabelsStr);
                    Except End;
                End;
                Param := ParamIter.NextSchObject;
            End;
        Finally
            Comp.SchIterator_Destroy(ParamIter);
        End;
    End;
End;

{ Return JSON fields (without outer braces) describing a placed component's    }
{ full visual bbox (body + visible labels), symbol-only body_bbox, and         }
{ per-label visible_labels array. Empty string when no bounds could be read.   }
Function SchComponentBBoxFieldsJson(Comp : ISch_Component) : String;
Var
    HasBody, HasVis : Boolean;
    BX1, BY1, BX2, BY2, VX1, VY1, VX2, VY2 : Double;
    LabelsJson, LabelsStr : String;
Begin
    Result := '';
    SchCollectComponentVisuals(Comp, HasBody, BX1, BY1, BX2, BY2,
        HasVis, VX1, VY1, VX2, VY2, LabelsJson, LabelsStr);
    If (Not HasBody) And (Not HasVis) Then Exit;
    Result := '"bbox":{"x1":' + FloatToJsonStr(VX1)
        + ',"y1":' + FloatToJsonStr(VY1)
        + ',"x2":' + FloatToJsonStr(VX2)
        + ',"y2":' + FloatToJsonStr(VY2)
        + ',"width":' + FloatToJsonStr(VX2 - VX1)
        + ',"height":' + FloatToJsonStr(VY2 - VY1) + '}';
    If HasBody Then
        Result := Result + ',"body_bbox":{"x1":' + FloatToJsonStr(BX1)
            + ',"y1":' + FloatToJsonStr(BY1)
            + ',"x2":' + FloatToJsonStr(BX2)
            + ',"y2":' + FloatToJsonStr(BY2) + '}';
    Result := Result + ',"visible_labels":[' + LabelsJson + ']';
End;

{ Compact pipe-separated visible label rectangles for obj_query VisibleLabels. }
Function SchComponentVisibleLabelsStr(Comp : ISch_Component) : String;
Var
    HasBody, HasVis : Boolean;
    BX1, BY1, BX2, BY2, VX1, VY1, VX2, VY2 : Double;
    LabelsJson, LabelsStr : String;
Begin
    SchCollectComponentVisuals(Comp, HasBody, BX1, BY1, BX2, BY2,
        HasVis, VX1, VY1, VX2, VY2, LabelsJson, LabelsStr);
    Result := LabelsStr;
End;

{ The pin map of a compiled part's current footprint model, as Altium       }
{ writes it: "(1:5),(2:2, 3, 4)". Pin 1 is on pad 5 and pin 2 on pads 2, 3  }
{ and 4. '' when there is none; each pin is then on the pad of its number.  }
Function CompiledPinMap(Comp : IComponent) : String;
Var
    Impl : IComponentImplementation;
Begin
    Result := '';
    Try
        Impl := Comp.DM_CurrentImplementation('PCBLIB');
        If Impl <> Nil Then Result := Impl.DM_PortMap;
    Except
        Result := '';
    End;
End;

{ The pads a pin is on, as ",U1.2,U1.3,", by the map CompiledPinMap gives.  }
{ A pin the map does not name is on the pad of its number.                  }
Function PadKeysOfPin(PinMap : String; Desig : String; PinNum : String) : String;
Var
    Map, Pads, Pad : String;
    P : Integer;
Begin
    Result := ',' + Desig + '.' + PinNum + ',';
    Map := StringReplace(PinMap, ' ', '', -1);
    P := Pos(UpperCase('(' + StringReplace(PinNum, ' ', '', -1) + ':'), UpperCase(Map));
    If P = 0 Then Exit;
    Pads := Copy(Map, P, Length(Map));
    Pads := Copy(Pads, Pos(':', Pads) + 1, Length(Pads));
    P := Pos(')', Pads);
    If P < 2 Then Exit;
    Pads := Copy(Pads, 1, P - 1) + ',';
    Result := ',';
    While Pads <> '' Do
    Begin
        P := Pos(',', Pads);
        Pad := Copy(Pads, 1, P - 1);
        Pads := Copy(Pads, P + 1, Length(Pads));
        If Pad <> '' Then Result := Result + Desig + '.' + Pad + ',';
    End;
End;

{ install-scripts writes the hash of this file into the deployed copy. }
Function UnitStamp_Utils(Dummy : Integer) : String;
Begin
    Result := 'dev';
End;
