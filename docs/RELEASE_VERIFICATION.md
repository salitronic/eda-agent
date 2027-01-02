# Release verification: 2027.01.02.4

Unless a section records live verification explicitly, the Pascal below has
been checked by FPC and the linter but **not executed by Altium's DelphiScript engine**. The two are not the
same: each accepts identifiers the other rejects, and an undeclared one
faults at runtime where `Try/Except` cannot catch it, halting the
polling loop.

Work top to bottom. Step 1 needs nothing but Altium and takes seconds,
and is the step most likely to catch a compile-level problem. If it
fails, stop and fix that before running the rest.

If there is only time for some of it, the risk is not evenly spread.
What separates the steps is whether the Altium property being written
is already written somewhere in shipped code, because a property that
works elsewhere cannot be an undeclared identifier:

| Step | Property | Written elsewhere? | Risk |
|---|---|---|---|
| 5, 3D placement | `StandoffHeight` | only by step 15, itself unverified | highest |
| 5, 3D placement | `Rotation` on a body | other object types only | high |
| 2, pin edges | `Symbol_OuterEdge`, `Symbol_InnerEdge` | only by `Library.pas` and, since step 44, `Generic.pas` | high, and can stop the loop; the inner edge has since run live through obj_modify |
| 7, enum words | `StrToPinElectrical` | yes, `Lib_AddPins` | medium |
| 4, DNP paste | `PasteMaskExpansion` | yes, `PCB_MakePasteGrid` | low, but it edits the board |
| 3, filled body | `AreaColor`, `IsSolid` | yes, `Generic.pas` | low |
| 5, 3D placement | `MoveByXY` | yes, `PCB_ReplicateLayout` | low |
| 11, copy and rename | `LibReference` | yes, `Lib_CreateSymbol` | low |
| 12, delete variant | `DM_RemoveProjectVariant` | no, nowhere | medium, ran live; it still destroys the entries |
| 13, sheet symbol filename | `Text` on a sheet symbol's sub-object | yes, on other objects | medium |
| 14, polygon pour options | `RemoveDead`, `RemoveNarrowNecks`, `RemoveIslandsByArea` | new here, and in two places at once | high, and it can stop the loop |
| 15, 3D body on a board | `StandoffHeight` on a free body | only by step 5, itself unverified | highest, shared with step 5 |
| 16, region kind | `Kind` on a region | read by four reference scripts, written by none | high, and it can stop the loop |
| 17, component UniqueId | `UniqueId` on a placed component | yes, `SwapLoadedSymbol` | highest, and a wrong id costs the next Update PCB |
| 18, pin owner part | `OwnerPartId` | yes, by two independent reference scripts | medium, behavioural not declarative |
| 6, mirrored text | `MirrorFlag` | yes, `PCB.pas` | lowest |
| 20, bulk vias | `Size`, `HoleSize`, `LowLayer`, `HighLayer` on a via | yes, `PCB_PlaceVia` | low |
| 20, track width | `Width` on a track, now in fractions of a mil | yes, `PCB_PlaceTrack` | low |
| 22, text size | `Size`, `Width` on a board text | yes, `Lib_AddFootprintText` | low |
| 22, silkscreen restore | `MoveToXY` on a designator | yes, `Generic.pas`, on components | low |
| 22, silkscreen anchors | `ChangeNameAutoposition` | yes, `PCB_AutoplaceSilkscreen` before this change | low |
| 23, via template | `CopyTo` on a via's template link | yes, `Library.pas`, on footprints only | highest, and it can stop the loop |
| 23, via mode | `Mode` on a via | yes, on pads, `PCB.pas` | medium |
| 23, via size | `Size`, `HoleSize` on a via | yes, `PCB_PlaceVia` | low |
| 23, Routing Via rule | `PreferedWidth`, `PreferedHoleWidth`, `MinHoleWidth`, `MaxHoleWidth` | no, nowhere | high, and it can stop the loop |
| 25, DbLib connection | `ConnectionString`, `LoginPrompt`, `Connected` on an ADO connection | no, nowhere | highest, and it can stop the loop |
| 25, DbLib query | `Connection` on an ADO query | no, nowhere | highest, and it can stop the loop |
| 25, DbLib record key | `ParamByName`, `Value` on an ADO parameter | no, nowhere | high, and it can stop the loop |
| 25, DbLib placement | `LoadComponentFromDatabaseLibrary` | no, nowhere | highest, and it edits the sheet |
| 25, DbLib placement | `AddSchObject`, `SetState_Orientation` | yes, `Gen_PlaceSchComponentFromLibrary` | low |
| 26, repour | `PolygonRepour` on the system options | no, nowhere | high, and it can stop the loop |
| 26, ECO direction | `AddStringParameter` with `Action=UpdateMe` | yes, `Proj_UpdatePCB` | high, and executing it edits the board |
| 26, exact vias | `Size`, `HoleSize` on a via, in fractions of a mil | yes, `PCB_PlaceVia` | low |
| 26, replicated part | `RegisterSchObjectInContainer` | yes, `Generic.pas` | medium |
| 26, footprint target | `CurrentComponent` | yes, `Lib_SetDesignator` | low |
| 26, copied footprint | `MoveByXY` on a footprint's primitives | yes, `Library.pas`, on a 3D body | medium |
| 27, lengths in mm | `TopXSize`, `TopYSize` on a pad, now from `CoordFromUnits` | yes, `Lib_AddFootprintPads` | low |
| 27, new document | `ShowDocument` on the new document | yes, `App_SetActiveDocument` | low |
| 28, simulation run | `AddStringParameter` with `ObjectKind=Simulator` | yes, `Proj_UpdatePCB` | medium, a process run rather than a write |
| 28, results saved | `SetFileName`, `DoFileSave` on the results document | yes, `App_CreateDocument` | low |
| 28, settings reload | `SupportsReload`, `DoFileLoad`, `UpdateModifiedDate` | no, nowhere | highest, and it can stop the loop |
| 29, slotted hole | `HoleType`, `HoleWidth` on a library pad | only by `PCBGeneric.pas`, on a board pad, itself new | high, and it can stop the loop |
| 29, pad mask expansion | `SolderMaskExpansion`, `SolderMaskExpansionValid` on a pad cache | yes, `PCB_SetViaSoldermaskRelief`, on a via's cache | medium, a library pad is new |
| 29, non-plated hole | `Plated` on a library pad | read in `PCB.pas`, written nowhere else | medium |
| 29, pad paste expansion | `PasteMaskExpansion`, `PasteMaskExpansionValid`, `SetState_Cache` | yes, `PCB_MakePasteGrid` | low, but now on a library pad |
| 29, paste windows | `SetOutlineContour`, `Replicate` on a region contour | yes, `PCB_PlaceRegion` | medium, a region in a footprint is new |
| 29, footprint height | `Height` on a footprint | yes, `Lib_SetFootprintHeight` | low |
| 31, board select | `Selected` on a board primitive, now read back | yes, `SetPCBProperty` | low |
| 31, sheet select | `Selection` on a schematic object, now read back | yes, `SetSchProperty` | low, the read is the one `Gen_ClearHighlights` makes |
| 32, DRC report stamp | `FileAge` on the board's .DRC report | yes, `Proj_ExportSTEP` | low |
| 32, managed loader | `LoadComponent` | yes, `Lib_GetVaultComponent`, also new; the call was recorded working on AD 26.9.1, before this rewrite | high, the whole managed placement depends on it |
| 32, managed placement | `AddSchObject` with a loaded managed component | yes, `PutLoadedComponent`, which file-library placement now shares | low |
| 32, dry run | `DestroySchObject` on a loaded component no sheet owns | yes, `Gen_CreateObject`, on objects never added | medium |
| 32, Workspace name | `LibraryIdentifier`, `LibIdentifierKind`, `VaultGUID` read off placed parts | yes, `VaultNameOnSheet`, also new | low |
| 32, managed lookups | `FindComponentLibraryPath`, `FindComponentDisplayPath`, `GetLifeCycleState`, `GetOrderedRevisionList`, `GetComponentPlacementParameters` | no, nowhere | low, each in its own Try and reported in `diag` when it raises |
| 33, plane net | `InternalPlaneNetName` on the board, written and read | no, nowhere | medium, the old layer-object route still runs when it does not read back |
| 33, net-class members | `IsMember` on a net class | yes, `PCB_AddTestpointsForNetClass` | low, but one call per class and net |
| 33, DbLib part | `CurrentPartID` on a placed DbLib part | yes, `SetSchProperty` | low |
| 33, pad designator | `Name` on a pad, through the generic setter | yes, `PCB_RenumberPads` | low |
| 33, poll timer | `Enabled` on the poll timer, read back after arming | yes, `StartMCPPump` writes it | low |
| 34, 3D body opacity | `BodyOpacity3D` on a component body | yes, `AddExtrudedBody`, on a new extruded body | high, a wrong member name stops the loop; used by several scripts in reference/ |
| 34, slot rotation | `HoleRotation` written on a library pad | only by `PCBGeneric.pas`, on a board pad, itself new | medium, read on the board side already |
| 34, pad copper centre | `BoundingRectangle` on a library pad | yes, `BuildViolationJson`, on any primitive | low |
| 34, pad setter | `SetState_Cache` on a library pad | yes, `Lib_AddFootprintPads` | low |
| 34, arc mirror | `StartAngle`, `EndAngle` written on a placed arc | yes, `Lib_AddSymbolArc` | low |
| 35, footprint switch | `SetState_CurrentComponent` on the library, away from the target and back | yes, `Lib_Link3DModel` | low |
| 35, freeing a removed primitive | `DestroyPCBObject` on a primitive just removed, inside the open iterator | only by `PCB.pas` (step 91), on a primitive never added to a board | medium, a freed primitive used again takes the loop down; ran 25 cycles live without a fault |
| 35, temporary holder | `GetUniqueCompName`, `DestroyPCBLibComp` on a footprint made for the delete | only by `Library.pas` and `RowsCreate.pas`, each on its own holder footprint | low, ran live in a single-footprint library |
| 36, body layer | `Layer` written on a library 3D body | yes, `PCB_Place3DBody` | low |
| 36, mechanical check | `IsMechanicalLayer` on LayerUtils | no, nowhere | high, a wrong member stops the loop; ran live, and used by scripts in reference/ |
| 36, assembly text | `UnderlyingString`, `Size`, `Width` on a new library text | yes, `Lib_AddFootprintText` | low |
| 36, settle after an add | `SetState_CurrentComponent` on the footprint already current | yes, `Lib_Link3DModel` | low, ran after all eight add kinds and survived save and restart |
| 36, modify bracket | `BeginModify`, `EndModify` round an obj_modify write and a placed body's move | yes, `PCB_SetTrackWidth` | low |
| 36, mask sides | `UseSeparateExpansions`, `SolderMaskBottomExpansion` on the pad cache | yes, `ApplyPadEdit` | medium, missing from the API reference; read and written live on pads and vias |
| 36, via hole edge | `SolderMaskExpansionFromHoleEdge` written on a via | only by `PCBGeneric.pas`, through the pad cast, itself new | high, the expansion assigned straight onto a via faults (measured again); this member and the cache route did not |
| 36, mechanical enabled | `MechanicalLayerEnabled` read on a library layer | yes, `Lib_GetMechLayers` | low |
| 36, rule gap | `Gap` read on a typed clearance rule | yes, `PCB_SetRuleProperties` | low |
| 36, designator mirror | `Location` written on a placed designator | yes, `SetSchLocation` | low |
| 32, footprint on a placed part | `ModelName` on a footprint implementation | yes, `Lib_SetModelName` | medium, now on a placed part rather than a library symbol |
| 32, footprint link name | `EntityName` on a model datafile link | yes, `Lib_NormalizeImplementations` | low |
| 37, via tenting | `SetState_IsTenting_Top`, `SetState_IsTenting_Bottom` on a footprint via | yes, `PCB_SetViaTenting` | low, written and read back live both ways; dropped silently unless the mask is manual |
| 37, paste flag | `SetState_IsTopPasteEnabled` on a library pad | only by `RowsPadVia.pas`, the rows pad writer, itself new | low, written and read back live both ways; dropped silently unless the paste is manual |
| 37, manual first | `SolderMaskExpansionValid`, `PasteMaskExpansionValid` set before the flag | yes, `PCB_SetViaSoldermaskRelief` | low |
| 37, via sizes | `SizeOnLayer` written on a via, `HoleSize` | yes, `PCB.pas` | medium, the size write is new on a via; read back live in mm |
| 37, grid switches | `SnapGridOn`, `VisibleGridOn` on a schematic | no, nowhere | low, switched off and on live and read back |
| 37, pin labels | `ShowName`, `ShowDesignator` on a pin | yes, `Library.pas` | low |
| 37, pin text | `Name_FontMode`, `Name_CustomFontID`, `Name_CustomColor`, `Designator_FontMode`, `Designator_CustomFontID`, `Designator_CustomColor` on a pin | no, nowhere | medium, read live; the writes are not run live |
| 39, polygon pour settings | `Grid`, `TrackSize`, `MinTrack`, `ArcApproximation`, `NeckWidthThreshold`, `IslandAreaThreshold`, `PolyHatchStyle`, `PourOver`, `UseOctagons` on a polygon | only by `PCBGeneric.pas`, itself new | low, read and written back live on AD 26.11 |
| 39, keepout restrictions | `IsKeepoutForCopper`, `IsKeepoutForTrack`, `IsKeepoutForVia`, `IsKeepoutForSMDPad`, `IsKeepoutForTHPad` | only by `PCBGeneric.pas`, itself new | low, written and read back live on keep-out tracks |
| 39, primitive net | `AddPCBObject` on a net | yes, `BindPrimitiveToNet` | low |
| 39, region arcs | `ShapeSegmentCount`, `UpdateContourFromShape` on a board region | yes, `Lib_AddFootprintRegions` | low |
| 39, entry font | `TextFontID` on a sheet entry | no, nowhere | low, read and written back live on AD 26.11 |
| 39, display mode | `DisplayMode` on a placed part | yes, `Library.pas`, on a library part | low, refused out of range and written live |
| 39, pin map | `MapAsString` on a footprint model | no, nowhere | low, written, read back and restored live |
| 39, footprint choice | `IsCurrent` on a placed part's footprint model | yes, `Library.pas` | medium, not yet run on a part with several models |
| 38, stack-up apply | `CopperThickness`, `DielectricHeight`, `DielectricConstant`, `DielectricType` on a board layer | yes, `PCB_ModifyLayer` | low, the same writes pcb_modify_layer makes, each read back |
| 40, body standoff | `StandoffHeight` written on a library 3D body already in place, not a STEP one | yes, `AddExtrudedBody`, on a body just created | low, run live on an extruded body |
| 40, model Z offset | `SetState` (RotX, RotY, RotZ, Dz) on a STEP body's model | yes, `Lib_Link3DModel`, on a model before it is bound; its Dz is new | low, signature measured live from the saved record; the rotations passed are the saved file's |
| 40, model reassigned | `Model` assigned back to a STEP body after SetState | yes, `Lib_Link3DModel`, on a body just created | low, it is what makes the Z offset save, measured live |
| 40, body height | `OverallHeight` written on a library 3D body | yes, `SetPCBProperty`, on a board body | low |
| 40, body opacity | `BodyOpacity3D` written on a library 3D body | yes, `SetPCBProperty`, on a board body | low |
| 40, body layer | `Layer` written on a library 3D body | yes, `Lib_MoveBodiesToLayer` | low |
| 41, symbol parts | `SetState_CurrentSchComponentAddPart`, `SetState_CurrentSchComponentRemovePart` on the library | no, nowhere | medium, each step read back; ran live both ways |
| 41, display modes | `SetState_CurrentSchComponentAddDisplayMode`, `SetState_CurrentSchComponentRemoveDisplayMode` on the library | no, nowhere | medium, each step read back; ran live both ways |
| 41, part to remove | `CurrentPartID`, `DisplayMode` written on a library symbol | yes, `Lib_CreateSymbol` | low |
| 41, model to STEP | `ExportToStep` on a 3D model | no, nowhere | medium, writes a file only; ran live |
| 41, board STEP | `Board3DModelExporter`, `ExportBoard3DModel` | no, nowhere | medium, writes a file only; ran live, and the dialog route stays behind it |
| 41, impedance profiles | `GetImpedanceProfileCount`, `GetImpedanceProfileByIndex`, `GetTraceImpedanceForLayer`, `CalculatedImpedance` | no, nowhere | low since step 50: per-profile reads ran on a board with profiles; the layer is asked for by ID |
| 42, variant API | `DM_AddProjectVariant`, `DM_SetName`, `DM_SetDescription` on a project and its new variant | no, nowhere | medium, ran live; the process route stays behind it |
| 42, variant entries | `DM_AddComponentVariation`, `DM_RemoveComponentVariation`, `DM_SetVariationKind`, `DM_SetAlternatePart` | no, nowhere | medium, ran live and read back |
| 42, net colours | `DM_SetNetColorByName` on a project | no, nowhere | low, ran live, set and cleared |
| 42, rule answers | `FindDominantRuleForObject`, `FindDominantRuleForObjectPair`, `Scope1Includes`, `CheckUnaryScope` | no, nowhere | low, reads only; ran live |
| 42, net clean-up | `CleanNet` on the board | no, nowhere | medium, edits routing; ran live |
| 42, drill pairs | `IsBackdrill`, `PlotDrillGuide`, `PlotDrillDrawing` on a drill pair | no, nowhere | low, ran live and restored |
| 42, part 3D | `SaveModelToFile` on a placed part | no, nowhere | low, writes a file only; ran live |
| 42, fast lookup | `GetPcbComponentByRefDes` on the board | no, nowhere | medium, every designator lookup runs it first; ran live, with the walk behind it |
| 42, generic board properties | `HolePositiveTolerance`, `MitreCorners`, `BorderWidth`, `EnablePinSwapping`, `BarCodeShowText` | no, nowhere | low, ran live and read back |
| 42, multiline text | `Multiline` on a board text | yes, `PCB_PlaceText` (a justified text is framed) | low, ran live and read back |
| 42, pin swapping | `SetState_SwapIdPart`, `SetState_SwapIdPin` on a symbol pin | no, nowhere | low, ran live and read back |
| 42, symbol aliases | `Alias_Add`, `Alias_Remove` on a symbol | no, nowhere | low, ran live and read back |
| 42, sheet options | `SetState_ReferenceZonesOn`, `SetState_CustomXZones`, `SetState_ShowTemplateGraphics` on a sheet | no, nowhere | low, ran live and restored |
| 43, xSignals | `CreateFromPins`, `AssignPinPairClass` on the board's pin pair manager | no, nowhere | medium, ran live; the new xSignal is read back by name |
| 43, text anchors | `ChangeNameAutoposition`, `ChangeCommentAutoposition` on a placed part | yes, `PCB_AutoplaceSilkscreen` | low, ran live; hidden text keeps its place |
| 43, auto position | `AutoPosition_NameComment` on a placed part | no, nowhere | low, ran live |
| 43, part text properties | `LockStrings`, `PrimitiveLock`, `FootprintDescription`, `DefaultPCB3DModel` on a placed part | only by `PCBGeneric.pas`, itself new | low, `LockStrings`, `PrimitiveLock` and `FootprintDescription` written and read back live |
| 43, project setup | `DM_MoveSourceDocument`, `DM_AddSearchPath`, `DM_SetAllowPortNetNames`, `DM_SetAllowSheetEntryNetNames` on a project | no, nowhere | medium, ran live, read back, saved and reopened |
| 43, library check | `Sch_LibraryRuleChecker_Create`, `ShowReport`, `Duplicate_Pins`, `Missing_Footprint` on a library's rule checker | no, nowhere | low, writes a report file only; ran live |
| 44, drill pair | `AddLayerPair` on the board | no, nowhere | medium, ran live; a copy and a non-copper layer are refused first |
| 44, net display | `ShowNetConnects`, `HideNetConnects`, `LoopRemoval` on a net | no, nowhere | low, ran live, read back and restored |
| 44, one footprint | `CreateNewComponent`, `CopyTo`, `RegisterComponent` on a fresh library | yes, library copy helpers | low, saves a new destination only; AD21 handler acceptance recorded below |
| 44, project library | `CreateLibraryFromProject` on a sheet | no, nowhere | low, writes a new library only; ran live |
| 44, scope and output | `DM_SetHierarchyMode`, `DM_SetOutputPath` on a project | no, nowhere | medium, ran live, read back and restored |
| 44, pin functions | `AddDefinedFunction`, `ClearDefinedFunctions` on a pin | no, nowhere | low, ran live and read back |
| 44, pin symbols | `Symbol_InnerEdge` written on a pin | yes, `Lib_AddPins` | low, ran live and read back |
| 44, more pin symbols | `Symbol_Inner`, `Symbol_Outer`, `Symbol_LineWidth`, `HiddenNetName` on a pin | no, nowhere | low, ran live and read back |
| 44, part display | `ShowHiddenPins`, `PinsMoveable`, `OverideColors`, `PinColor` on a symbol | no, nowhere | low, ran live, read back and restored |
| 44, pad ids | `JumperID`, `SwapID_Pad`, `SwapID_Part` on a pad | no, nowhere | low, ran live, read back and cleared |
| 45, board grids | `SnapGridSizeX`, `TrackGridSize`, `ViaGridSize`, `DrawDotGrid` on the board | no, nowhere | low, ran live, read back and restored |
| 45, part STEP | `SaveModelToFileAsPart` on a placed part | no, nowhere | low, writes a file only; ran live |
| 45, auto-save | `DM_SetRecoveryParameters` on the workspace | no, nowhere | medium, changes an Altium setting; ran live and restored |
| 45, net kinds | `DM_IsLocal`, `DM_ElectricalString`, `DM_SuppressERC`, bus members on a net | no, nowhere | low, reads only; ran live |
| 45, project options | `DM_SetAppendSheetNumberToLocalNets`, `DM_SetPinSwapBy_Netlabel`, `DM_SetPinSwapBy_Pin` | no, nowhere | low, ran live, read back and restored |
| 45, pour switches | `DrawDeadCopper`, `DrawRemovedNecks`, `DrawRemovedIslands`, `ExpandOutline` on a pour | no, nowhere | low, ran live and restored |
| 45, pour switches | `AutoGenerateName` on a pour | yes, `PCBSetPoly` clears it when a polygon Name is written (#150) | low, ran live and restored; `AutoGenerateName` renames the pour |
| 45, inverted text | `TTFInvertedTextJustify`, `TTFOffsetFromInvertedRect` on board text | no, nowhere | low, ran live, read back and restored |
| 45, inverted margin | `InvertedTTTextBorder` on board text | yes, `PCB_PlaceText` (the margin on create) | low, ran live, read back and restored |
| 45, text inversion | `Inverted`, `UseInvertedRectangle` on board text | yes, `Lib_ConvertDesignatorsToStroke` | low, ran live, read back and restored |
| 45, parameters and ports | `ReadOnlyState`, `ParamType`, synchronize switches; port `AutoSize`, `OverrideDisplayString`, `HarnessColor` | no, nowhere | low, ran live, read back and restored |
| 45, pin label positions | `Name_PositionMode`, `Name_CustomPosition_Margin`, `Designator_PositionMode`, `Designator_CustomPosition_Margin` and their rotations on a pin | no, nowhere | low, ran live, read back and cleared |
| 46, board view options | `ShowPadNets`, `ShowPadNumbers`, `ShowViaNets`, `SingleLayerMode`, `DisplaySpecialStrings`, `HighlightFull` on the PCB preferences | no, nowhere | medium, changes Altium's preferences; ran live and restored |
| 46, board edit options | `RotationStep`, `ProtectLockedPrimitives`, `OnlySelectVisible`, `DuplicateDesignatorsAllowed` on the PCB preferences | no, nowhere | medium, changes Altium's preferences; ran live and restored |
| 46, schematic options | `SnapToHotSpot`, `ComponentsCutWires`, `PinNameMargin`, `StringIncA`, `DefaultPowerGndName` on the schematic preferences | no, nowhere | medium, changes Altium's preferences; ran live and restored |
| 46, electrical grid | `HotspotGridSize`, `HotspotGridOn` on a sheet | no, nowhere | low, ran live and read back |
| 46, net colour and jumpers | `OverrideColorForDraw` on a net | no, nowhere | low, ran live and restored |
| 46, board part extras | `SourceDescription`, `ChannelOffset`, `GroupNum` on a part | no, nowhere | low, ran live and restored |
| 46, board pad extras | `SwappedPadName`, `OwnerPart_ID` on a pad | no, nowhere | low, ran live and cleared |
| 46, pin and part extras | `DefaultValue`, `FormalType` on a pin; `LibraryPath`, `AliasAsText` on a part | no, nowhere | low, ran live and restored |
| 47, routing options | `InteractiveRouteMode`, `PlowThroughPolygons`, `AutoVia`, `PlaceShoveDepth`, `UseSmartTrackEnds` on the PCB preferences | no, nowhere | medium, changes Altium's preferences; ran live and restored |
| 47, view and edit additions | `PlaneDrawMode`, `DraftTrackThreshold`, `DragMode`, `ComponentMoveKind` on the PCB preferences | no, nowhere | medium, changes Altium's preferences; ran live and restored |
| 47, board options | `PolygonNameTemplate` on the board | no, nowhere | low, ran live and restored |
| 47, schematic display options | `ExpandComponentDesignators`, `WatermarkReadOnlySheet`, `AlwaysDrag`, `DefaultTemplateFileName` on the schematic preferences | no, nowhere | medium, changes Altium's preferences; ran live and restored |
| 47, pair impedance | `ImpedanceDriven`, `MinImpedance`, `MaxImpedance`, `FavoredImpedance` on a differential pair rule | no, nowhere | low, ran live and read back |
| 47, 3D body extras | `Texture`, `TextureRotation` on a 3D body | no, nowhere | low, ran live and restored |
| 48, grow pour | `GrowPolyshape` on a pour | no, nowhere | medium, moves a pour outline; ran live and moved back |
| 48, rule settings | `MaxHeight`, `VerticalGap`, `MinSetBack`, `NetAntennaeTolerance`, `FanoutStyle`, `CheckConnectedCopper` on rules | no, nowhere | low, ran live, read back and restored |
| 48, wire tidy | `OptimizeUseOfPolylines` on a sheet | no, nowhere | medium, rewrites a sheet's wires; ran live, closed unsaved |
| 48, pre-routes | `IsPreRoute`, `UserRouted` on tracks, arcs and vias | no, nowhere | low, ran live and cleared |
| 48, paste openings | `PasteMaskExpansionMode`, `PasteMaskUsePercent`, `PasteMaskPercent`, `PasteMaskEnabled` on pads and vias | no, nowhere | low, ran live, board closed unsaved |
| 49, split lines | `CreateSplitLine`, `DeleteSplitLine`, `RebuildSplitBoardRegions` on the outline | yes, `FlexRebuildRegions` (rebuild) | high, rebuilds regions; refused on a board whose regions are not all from split lines; ran live |
| 49, region settings | `Locked3D` on a board region | no, nowhere | low, ran live and read back |
| 49, layer stacks | `CreateSubstack`, `RemoveSubstack`, `EnableLayer`, `DisableLayer`, `IsFlex` on the layer stack | no, nowhere | medium, changes the stack; ran live and restored |
| 49, bend lines | `CreateBendingLine`, `DeleteBendingLine`, `FoldIndex` on a region's bend lines | yes, `FlexRestoreBends` (puts bend lines back after a rebuild) | low, ran live and restored |
| 49, Advanced rigid-flex | `GetBoardRegionAtPoint` on the board, read against the board's own bend line list | no, nowhere | medium, split and unsplit rebuild regions and put the board's bend lines back; ran live on a copy of the #544 board, saved copy kept 2 regions, the split line and 4 bend lines |
| 50, dielectrics | `DielectricLossTangent`, `IsStiffener`, `DielectricHeight` on a dielectric or mask layer | no, nowhere | medium, changes the stack; ran live and restored |
| 50, stack style | `LayerStackStyle` on the master stack | no, nowhere | medium, ran live and restored |
| 50, impedance profiles | `CreateImpedanceProfile`, `RemoveImpedanceProfile`, `CreateTraceImpedance`, `TraceMinWidth`, `UseSolderMask` | no, nowhere | low, ran live on a copy |
| 50, layer order | `InsertInStackBelow`, `InsertInStackAbove` on the stack | no, nowhere | medium, ran live on a copy |
| 51, output setup | `GerberOptions`, `PrinterOptions` on the board | no, nowhere | low, saved in the board; ran live, read back and restored |
| 51, testpoint rules | `SetState_MinSize` and the other Testpoint Style setters | no, nowhere | low, ran live and restored |
| 51, preferences | `Paste_InSameNet`, `RepeatX`, `QuestionDelete`, `AutoPanSpeed`, `PadViaFontName`, `BoardAreaColor` in the board editor preferences; `StringIncRemoveLeadingZero`, `CutterFixedLength` in the schematic ones | no, nowhere | low, Altium-wide; ran live and restored |
| 51, grids and pads | `BigVisibleGridMultFactor`, `SnapGridUnit` on the board; `DrillType` on a pad; `BorderSpaceType` on board text | no, nowhere | low, ran live, read back and restored |
| 51, net colours | `Color` on a board net, taken from the project's net colour | yes, `Generic.pas` (schematic objects) | low, ran live and restored |
| 51, sheet zones | `ObjectReferenceZone` on a sheet | no, nowhere | none, read only |
| 52, unpoured pours | `GetDefaultName` on a polygon | no, nowhere | low, names an unnamed pour; ran live |
| 52, library delete | `GetComponentByName` on the library | yes, `Library.pas` (PcbLibTarget) | medium, removes primitives; ran live after a clean restart |
| 53, probes | `AddSchObject` of parameters on a probe | yes, on components and parameter sets | low, adds a probe's own parameters; ran live |
| 53, settings reload | `DoFileLoad` on a settings document reporting `SupportsReload` False | no, nowhere | low, a .simcfg only; ran live |
| 54, variant values | `DM_AddParameterVariation`, `DM_SetParameterName`, `DM_SetVariedValue`, `DM_RemoveParameterVariation` on a part's variant entry | no, nowhere | low, the .PrjPcb only; ran live, saved and reopened on a scratch copy |
| 54, variant names | `DM_SetName`, `DM_SetDescription` on an existing variant | yes, `Proj_CreateVariant` on a new one | low, ran live, saved and reopened |
| 54, current variant | `DM_SetCurrentProjectVariant` on the project | no, nowhere | low, ran live and set back to the base design |
| 54, alternate link | `DM_SetLibIdentifierKind`, `DM_SetLibraryIdentifier`, `DM_SetSourceLibraryName`, `DM_SetSymbolReference`, `DM_SetDesignItemID`, `DM_SetFootprint`, `DM_SetIsSameFootprint` on an alternate's library link | no, nowhere | low, ran live, saved and reopened |
| 54, variant parameters | `DM_AddParameter` on a variant | no, nowhere | low, copies a variant's own parameters; the scratch variants had none |
| 55, PCB library from a board | `SetFileName`, `DoFileSave` on the library Altium's Make PCB Library opens | yes, `PCB_SaveCopyAs` | low, writes a new .PcbLib only; ran live on a scratch copy |
| 55, integrated library from a project | `Focus` on a project document before Make Integrated Library | yes, `Application.pas` | low, writes <project>.IntLib only; ran live |
| 55, PCB library check | `PrimPrimDistance` between a footprint's copper, `CurrentComponent` set per footprint and put back | yes, `Audit.pas` | none, reads only; ran live with a short, a loose track, a doubled track, a bottom-only footprint and an offset origin |
| 55, pin timing | `PinPackageLength`, `PropagationDelay` on a symbol pin | no, nowhere | low, the symbol only; ran live, saved and reopened |
| 55, supplier links | `RemoveSchObject`, `AddSchObject` of numbered parameters on a symbol | yes, `Lib_BatchSetParams` | low, the symbol's link parameters only; ran live, saved and reopened |
| 55, pad/via templates | `AddTemplateByPrimitive`, `AddExternalTemplate` on a pad/via library | no, nowhere | low, the board's own template list and new .PvLib files; ran live and reopened |
| 55, pad/via install | `InstallLibrary` on the pad/via library manager | yes, `Lib_InstallLibrary` | low, installed and uninstalled live |
| 56, port width | `AutoSize` on a port, cleared before its width is set | no, nowhere | low, one port; ran live, 600 mil read back |
| 56, sheet fonts | `TextFontID` on new ports, power ports, text frames and sheet entries | no, nowhere | low, ran live on a scratch sheet |
| 56, loaded part link | `SourceLibraryName`, `LibraryIdentifier` on a part placed from a library | yes, `Library.pas` | low, ran live: `*` became the IntLib's name |
| 57, model rotation | `SetState` on a footprint body's model before it is bound | yes, `Lib_Set3DBody` | low, ran live on a scratch library and restored |
| 57, body position | `MoveByXY` on a footprint body | yes, `PCB.pas` | low, ran live on a scratch library and moved back |
| 57, xSignal class | `AddMember` on an xSignal class | no, nowhere | low, ran live on a scratch board, unsaved |
| 57, part parameters | `SetState_IterationDepth` on a part's parameter iterator | yes, `Project.pas` | low, narrows a write to the part's own parameters |
| 57, layer display | `IsInLayerStack` on a layer | no, nowhere | none, read only; ran live |
| 57, class members | `DM_Members` on a compiled object class | no, nowhere | none, read only |
| 57, net directives | `DM_Directives` on a compiled net | no, nowhere | none, read only; ran live |
| 60, part parameters on the board | `SetOrNewValueByName`, `TryRemoveByName` on a placed part's parameters | no, nowhere | low, one part; ran live on a scratch board, read back from the list, unsaved |
| 60, local grids | `SetProperty_GridStepX`, `SetProperty_AngularStep` on a new grid | no, nowhere | low, the new grid only; ran live and deleted |
| 60, guides | `DeleteAllGuides` on the board's grid manager | no, nowhere | low, removes guides only; ran live |
| 60, STEP settings | `SetState_ExportFoldedBoard` on the STEP exporter | no, nowhere | low, Altium's kept export settings; ran live, written back unchanged |
| 60, generated documents | `DM_AddGeneratedDocument` on a project | no, nowhere | low, lists a file under Generated; ran live on a scratch project, unsaved |
| 62, label rotation | `RotateBy90` by 90 and back on a part or sheet symbol, to reposition its labels | no, nowhere | low, the object returns to its rotation; ran live, size and entries unchanged, saved and reopened |
| 62, label autoposition | `Autoposition` on a sheet symbol's name and file name | yes, `Library.pas` (a symbol's labels) | low, ran live on a scratch sheet |
| 62, label font | `FontId` on a sheet symbol's name and file name, a part's designator and comment (issue #229) | yes, `Library.pas` (a symbol's labels), `TidyLoadedComponent` (a placed part's designator) | low, a font id below 1 or not a number is refused before the write; ran live on a scratch sheet, saved and reopened |
| 62, note and text frame text | `TextColor`, `WordWrap`, `ClipToRect`, `TextMargin` on a note or text frame, `ShowBorder` on a text frame, `Author` on a note | yes, `Gen_PlaceTextFrame` (WordWrap, ClipToRect, ShowBorder) | low, one object; ran live on a scratch sheet, saved and reopened |
| 62, net name display | `ShowNetName` on a power port, off-sheet connector or port | yes, `Gen_PlacePowerPort` (power ports) | low, one object; ran live, saved and reopened |
| 62, off-sheet connector side | `CrossSheetStyle` on an off-sheet connector, through obj_modify; the placer's side option wrote a sheet entry's member and stopped the loop, and now writes this | yes, `Gen_PlaceCrossSheetConnector` | low, one object; ran live, saved and reopened |
| 62, port height | `Height` on a port, in mils | yes, `Library.pas` (a footprint's height, not a port) | low, one object; ran live, saved and reopened |
| 62, shape transparency and line style | `Transparent` on a rectangle or ellipse, `LineStyle` on a line or rectangle | only by `RowsSchGraph.pas` (lines and polylines), itself new | low, one object; ran live, saved and reopened; types that drop them on save are refused |
| 63, flight time | `MaximumFlightTime` on a Flight Time rising or falling rule | no, nowhere | low, one rule; ran live, read back and in Altium's descriptor |
| 63, impedance limits | `Minimum`, `Maximum` on an Impedance rule | no, nowhere | low, one rule; ran live, read back and in Altium's descriptor |
| 63, length limits | `MinLimit`, `MaxLimit` on a Length rule | yes, `PCB_CreateDesignRule` (hole size) | low, one rule; ran live, read back and in Altium's descriptor |
| 64, selection filter | `SelectedObjects_FilterDisabled` on the board | no, nowhere | low, put back in a Finally; ran live through a connected-copper selection |
| 64, Online DRC | `DoOnlineDRC` in the PCB editor options | no, nowhere | low, an editor preference; read live here, set by its author on AD 25.8.1 |
| 64, embedded records | `Description` on an embedded object | yes, `Library.pas` (footprint descriptions) | low, one record; ran live, read back, undone |
| 64, layer move | `IntelliMoveLayerUp`, `IntelliMoveLayerDown` on the Layer Stack Manager's editor | no, nowhere | medium, reorders the stack; ran live down and back up, tracks stayed on their layers |
| 64, stack sync | `ApplyToPcb`, `SetState_IsSymmetric` on the Layer Stack Manager's document and stack | no, nowhere | medium, writes the manager's model into the board; ran live, board stack compared before and after, saved and reopened |
| 65, blanket outline | `VerticesCount`, `Vertex` on a blanket | yes, `Lib_AddSymbolPolygon` (symbol polygons) | low, the same vertex writes as a symbol polygon; ran live on a scratch sheet, read back |
| 65, blanket style | `LineStyle`, `Collapsed`, `Transparent` on a blanket | yes, `Gen_PlaceBlanket` (sch_place_blanket) | low, display only; ran live on a scratch sheet, read back |
| 68, placed footprint | `IsCurrent` on a placed part's footprint model | yes, `ChooseFootprintModel` (placing with a footprint) | low, the flag ends where it started; ran live on a scratch sheet, compiled footprint read back |
| 69, directive, No ERC and mask options | `Style`, `Orientation` on a directive, `Symbol` on a No ERC, `Collapsed` on a compile mask | yes, `Generic.pas` (obj_modify and blanket writes) | low, display only; ran live on a scratch sheet, read back |
| 70, pad relief | `UseCustomRelief`, `DefinedType`, `ConductorWidth`, `AirGapWidth`, `ConnectStyle`, `Entries` on a pad's own thermal relief | no, nowhere | medium, changes how a pour joins the pad; ran live on a scratch board, read back and put back to the rule |
| 78, text frame style | `AreaColor`, `TextColor`, `TextMargin` on a new text frame | yes, `SetSchProperty` (obj_modify on placed frames) | low, display only; ran live on a scratch sheet, read back |
| 79, frame corner and part | `Corner` on a text frame, `SetState_CurrentPartID` before a DbLib part joins the sheet | yes, `SetSchProperty` | low; the corner ran live on a scratch sheet and read back, the DbLib part was not measured here |
| 79, dimension texts | `TextSuffix` on a dimension, read back after the write | yes, `PCBSetExtra` | low, display only; ran live on a scratch board, read back |
| 82, footprint label text | `UseTTFonts`, `MirrorFlag`, `ChangeNameAutoposition` on a placed part's designator and comment | yes, `PCBGeneric.pas` | low, display only; ran live on an imported board, heights read back at KiCad's 0.8 and 1 mm |
| 88, text visibility and a batch move | `NameOn`, `CommentOn` through obj_modify on a placed part | yes, `PCB.pas` (pcb_set_text_visibility, copy placement) | low, display only; ran live, the designator then read hidden |
| 89, grids, references, layer copper, title block | `SetProperty_QuadrantSizeX`, `SetState_RefTopLayer`, `CopperThickness`, `SetState_TitleBlockOn` on a grid, an impedance line, a new layer and a sheet | partly, `PCB_ModifyLayer` writes the copper thickness | low; grid size and references change no copper, ran live on scratch copies and read back |
| 90, DbLib quote, parts removed from the middle | `CurrentPartID` before a library Remove Part | yes, `Library.pas` (Lib_SetSymbolParts removes the last part the same way) | low; each removal is checked against every other part's pins and objects, ran live on a scratch library |
| 91, clearance table, silk-to-mask choice, uncoupled run | `SetClearance`, `GetClearance` on a Clearance rule with two primitives made for the call and destroyed; `SetState_IsClearanceToExposedCopper` on a Silk To Solder Mask rule; `MaxUncoupledLength` on an existing pair rule | partly, `PCB_CreateDesignRule` (the uncoupled length on create) | low; rule values only, each read back; ran live on a scratch copy and closed without saving |
| 92, grid look, impedance solve, custom pad spokes | `SetProperty_Color`, `SetProperty_ColorLarge` on the default grid inside `BeginUpdate` / `EndUpdate`; `ComputeImpedance` and `ApplyToPcb` on the Layer Stack Manager's document; `ImpedanceProfileId` on width and pair rules after a model load | only by `PCB.pas` (pcb_set_grids, pcb.compute_impedance), each new | low; display settings and the manager's own solve and apply, read back; ran live on a scratch copy |
| 93, custom pad shape | `LinkCustomShape` with a region never added to the footprint, then `HasCustomShapes` | only by `Library.pas` and `PCB.pas` (the footprint and the board route), both new | medium, a new route; ran live, saved, closed and reopened with the shape kept |
| 93, board custom pads | `LinkCustomShape` and `HasCustomShapes` on a free pad on a board, its region never added to the board | yes, `Library.pas` (the footprint route, step 93) | low; the footprint's call on a board pad, ran live on a scratch board, saved and read back |
| 93, custom pad arc edges | `GetState_RegionShapeOnLayer` on the pad just made, its shape's segments counted | no, read only, by `Library.pas` (`PadShapeArcEdges`, called by both routes) | low, a read inside Try, -1 when it fails; ran live on a scratch board and library |
| 94, sensor electrodes | `LinkCustomShape` (step 93) and the top paste opening through lib_set_pad_properties | yes, `Library.pas` (steps 93 and the pad properties writer) | low; no new identifier, each pattern ran live on a scratch library with paste read back off |
| 97, fill and region mask values | `SetState_SolderMaskExpansion`, `SetState_PasteMaskExpansion` on a fill or region | no, nowhere | high, can stop Altium (assigning the expansion on a fill did, in an old script); the setter ran live on a scratch board and library with no fault |
| 97, fill and region mask modes | `SetState_SolderMaskExpansionMode`, `SetState_PasteMaskExpansionMode`, `GetState_SolderMaskExpansionMode`, `GetState_PasteMaskExpansionMode` on a fill or region | no, nowhere | medium; ran live, kept over save and reopen |
| 97, paste tick | `SetState_PasteMaskEnabled`, `GetState_PasteMaskEnabled` on a fill or region | no, nowhere | low; ran live: without it Altium saved a manual paste as no paste mask |
| 97, free primitive | `IsFreePrimitive` on any board object | no, nowhere | none, read only |
| 98, via IPC-4761 type | `ViaStructureType` written on a board via and a footprint via, read back through `ViaStructure.StructureType` | no, new (the read members were already used by pcb.via_structures) | medium, a new member; ran live on AD 26.12 on scratch copies (rows, set_via_properties, add_footprint_vias), kept after save and reopen; not tried on AD 25 |
| 99, directive names | `Name` on a parameter set and a probe, through the generic writer | yes, `NewParamSet` writes it on a parameter set | low; ran live on AD 26.12, read back; not run on AD 25 |
| 101, pad mask and paste shape | `SetState_StackShapeOnLayer` with eNoShape on a pad's mask and paste layers, read back through `StackShapeOnLayer` | yes, `Library.pas` and `PCB.pas` write it on copper layers (roundrect pads) | low; ran live on AD 26.11 on a scratch PcbLib, kept after save and reopen |
| 102, read-only files are not saved | `FileGetAttr` on a document before it is saved | no | low; a misread attribute leaves a file unsaved and names it |
| 103, a named library is the one worked on | `NamedLibraryProblem` before the commands that use the current library | no | low; a library Altium will not bring forward is refused and nothing is changed |
| 104, reading a saved project file leaves the open sheets alone | `DropStandIns` and the stand-in files under the workspace | no | medium; a project with documents on another drive still shares those with the copy |
| 105, a placed part gets its own id | `DM_GenerateUniqueID` on the workspace, for the id a placed part gets | no, new | medium, a wrong id costs the next Update PCB; ran live on AD 26.12 on scratch sheets from a .SchLib, not run for a DbLib, a Workspace part or a harness connector |
| 106, symbol names are unique | `LibReference` on a library symbol | yes, `Lib_RenameComponent` | low, the name is checked before the write; ran live on AD 26.12 on scratch libraries, saved and reopened |
| 107, a board filter is split once for the walk | `SplitFilterPCB` and `MatchesSplitPCB`, no Altium property | no | medium, every board query, modify and delete by filter goes through it; ran live on AD 26.12 on scratch boards, each result checked against an unfiltered read |
| 108, pin maps | `MapAsString` on a footprint model | yes, `Generic.pas` before this change | low, ran live |
| 109, a text is moved | `MoveByXY` on board and library text, `AdvanceSnapping` on board text | yes, `PCBGeneric.pas` moves a text this way; the property is new | low, ran live on AD 26.12, box and anchor read back |
| 111, a rule's Enabled box | `DRCEnabled` on any rule | yes, `PCB.pas` (the batch rule switch) | low; read back in the reply, ran live on AD 23.3.1 and 26.12 |
| 111, a changed pour | `GetState_CopperPourInvalid` on a polygon | no, new | none, read only; ran live on AD 23.3.1 and 26.12, not tried on AD 20 |
| 112, kept parameters | `IsHidden`, `ShowName` and `Location` on a new parameter | yes, `Generic.pas` | low; saved, reopened and read back on AD 26.12 |
| 113, width batch | `Width` on a track | yes, `PCB.pas` (`PCB_SetTrackWidth`) | low; backup, write, repour and readback ran live on AD 26.12 |

Steps 5 and 2 are the ones that justify a live session. The bottom rows
write properties this codebase already exercises, so they are checking
the new call site rather than the API.

Step 5 appears three times because its properties do not share a risk.
`MoveByXY` is inherited from `IPCB_Primitive` and `PCB_ReplicateLayout`
already calls it, so it cannot be an undeclared identifier and a failure
there would be behavioural: whether moving a group moves its children.
`Rotation` is written on pads, texts, fills and components but never on
a body, and DelphiScript resolves a property against the object in hand,
so another interface accepting it proves nothing here. Only
`StandoffHeight` is entirely unexercised.

Two steps now write `StandoffHeight` and neither has run, so they do not
vouch for each other: steps 5 and 15 share one unproven identifier. Run
whichever is easier and the other drops to a behavioural check.

### What this release adds, and why it is a different kind of risk

The steps above check whether an identifier exists. This release
carries almost none of that risk: every Altium property and method it
touches is already written somewhere in shipped code, so an undeclared
identifier is close to ruled out by construction. The cross-document
hints touch no Altium API at all, being string handling only.

`Proj_UpdatePCB` now reads `DM_FocusedDocument` and `DM_DocumentKind`
before comparing, and refuses while a schematic is focused. Both
identifiers are already used across several units, so neither is new
exposure. Everything else is string handling: the reply fields that
used to overstate what had been checked, and the removal of the
`Client:RunMenu` fallback in `App_ExecuteMenu`, which now refuses an
unmapped path instead of guessing a MenuID.

One thing here cannot be settled by running the steps below. The
refusal is deliberately absent from `Proj_UpdateSchematic`, the
opposite direction, because the focus Altium wants there has never been
measured. If you exercise that direction, record what it does.

Footprint height is the same shape of risk, which is to say almost
none. `Lib_SetFootprintHeight` writes `Footprint.Height`, which the
height sweep beside it has always written, and reads the library
through the same iterator thirty-odd other handlers use. What is new is
a DIRECTION: the sweep can now lower a height to the model, not only
raise it. Check it by setting a footprint absurdly tall by hand, running
the sweep in `match` mode, and confirming it comes back down. Confirm
the reverse too, that `raise` leaves it alone, because a mode that
ignores its argument would pass the first test on its own.

The case worth being careful about is a footprint with NO 3D body. It
must not be written at all. Writing the 0 that an absent model implies
does not relax placement-collision DRC, it disables it for that part,
and doing that across every unmodelled footprint would switch the rule
off wholesale while reporting a clean sweep. Run `match` on a library
where at least one footprint has no model, and check that footprint's
height is untouched and that its name comes back under
`without_model_names`.

What it adds instead is **logic that decides what to touch**, which
fails silently rather than loudly:

| Added | What could go wrong | How you would know |
|---|---|---|
| `GetPCBBoardForMutation` | An edit refuses when it should proceed, or proceeds when two boards are open and none focused | Open two PcbDocs, focus neither, run `pcb_delete_object`. It must refuse and name both |
| Board mechanical layers | A paired kind is written on the layer rather than the pair, which silently does nothing | Set a paired kind, then read it back with `pcb_get_mech_layer_names` |
| `lib_delete_footprint_primitives` | Removes from the wrong footprint, or takes pads with it | Probe the footprint first, delete one layer, probe again and compare pad count |
| Library parameter delete | Matches zero and reports success | Delete a named parameter from a library symbol, then read the symbol's parameters |
| Multi-part scope suffix | Returns part one's pins under another part's name | `lib_get_pin_list` on a multi-part symbol with `@2` and `@3`, and compare the counts |
| Cross-document hints | The hint is appended to an error it does not apply to, or doubles up on a message that already names a tool | Focus a SchDoc and run `pcb_delete_object`. The refusal must name the PCB tool once, and read as one sentence |
| Refusals name the focused document | A wrong-document refusal says what is missing and not what is there, so the caller goes looking for whatever took the focus | Focus a SchLib and run `sch_place_components`. The refusal must name the .SchLib by file name only, no folder, and still carry the `lib_` hint once. Name the library something containing `lib_` and repeat: the hint must still appear |

None of these can halt the polling loop the way an undeclared
identifier does, so they are safe to run in any order and safe to run
last. The cost of getting one wrong is a wrong answer, not a dead
bridge.

### Carried from the previous build: five fixes whose symptom was silence

These came out of one live session and a bug report, and they share a
shape: the tool reported success, the board or sheet did not agree, and
nothing anywhere said so. A guard test covers each one against the
source, which is not the same as having watched it work.

| Fixed | What it did before | How you would know it is fixed |
|---|---|---|
| Component movers use `MoveByXY` | Assigning `Comp.x` moved the record and left every pad where it was, so the pour kept clearing the old footprint and the DRC kept measuring it | Move a placed component with `pcb_move_components`, then `pcb_repour_polygons`. The copper must clear the NEW position and nothing at the old one |
| Placed copper joins its net | `Prim.Net := N` sets a reference, but the net keeps its own collection and connectivity, the ratsnest and the pour all walk that one. Copper had a net, reported that net, and was invisible to everything downstream | `pcb_place_via` on a named net, then `pcb_get_unrouted_nets`. The via must count as connected, and a pour on that net must give it thermal relief |
| Schematic writes mark the document | A write that does not set the modified flag is invisible to `SmartCompile`, which checks `ProjectHasDirtyDocs` and skips. Symptom: ERC and the netlist keep reporting the state before your edit until the sheet is reopened | Place something with `sch_place_no_erc`, then `app_context`. The sheet must appear in `unsaved`, and `proj_run_erc` must see the edit without a reopen |
| Position reads resolve per type | `GetPCBProperty` read `Obj.x` off the declared `IPCB_Primitive`. A type that does not publish it raised "Undeclared identifier: x", which the engine shows as a modal before any `Try/Except` runs, stopping the polling loop | `obj_query` a text object's position, then an arc's. Both must answer, and a track must come back `unreadable` rather than with one of its ends |
| `app_context` can see unsaved work | It filtered the open-document list on a `modified` key the handler never emitted, so the list was always empty and every session opened reporting itself clean | Edit any sheet without saving, then `app_context`. `unsaved` must name it |

`pcb_set_via_soldermask_relief` refuses on this build rather than being
fixed. The write crashes the scripting engine on AD 26.10.1.6, measured twice on a scratch
board with three vias and nothing else, once through `BeginModify` and
once through `SendMessageToRobots`. Because the fault lands between
`PreProcess` and `PostProcess` it also leaves an open transaction
behind it.

The refusal is in the PYTHON tool, and that is the half to check.
Reaching the handler means putting the command on the wire, and any
session running a deployed script from before the refusal landed still has the
crashing write in it. Confirm the tool answers `NOT_SCRIPTABLE`
instantly and that `bridge_trace.log` shows no request for it.

### Three new design-rule kinds, and these DO carry identifier risk

Unlike everything else in this release, these write Altium symbols this
codebase has never used. Run them before anything else in a session you
mind losing, because an undeclared identifier here stops the polling
loop rather than returning an error.

| `rule_type` | Symbols | Evidence they exist | How to check |
|---|---|---|---|
| `paste_mask_expansion` | `eRule_PasteMaskExpansion`, `IPCB_PasteMaskExpansionRule.Expansion` | `NofittedNoPaste.pas` in the reference corpus creates one exactly this way | Create one, then read it back with `pcb_get_design_rules` and look at `descriptor`, not `rule_kind`, which is a raw enum ordinal |
| `solder_mask_expansion` | `eRule_SolderMaskExpansion`, `IPCB_SolderMaskExpansionRule.Expansion` | enum used by three reference scripts; interface and property in the SDK reference. The FACTORY call is unproven | Create with `scope="IsVia"` and a negative value, then look at the mask layer over a via |
| `vias_under_smd` | `eRule_ViasUnderSMD`, `IPCB_ViasUnderSMDConstraint.Allowed` | same: enum used by three reference scripts, interface and property documented, factory call unproven | Create with `allowed=false`, place a via inside an SMD pad, run DRC |

`paste_mask_expansion` is the one to run first. It is the only one of
the three whose factory call is demonstrated by working published code,
so if it fails the problem is this handler rather than the symbol, and
if it succeeds the other two are down to their own enum values.

These close the gap the via-relief refusal used to point at: tenting is
a Solder Mask Expansion rule scoped `IsVia`, and via-in-pad is caught
by Vias Under SMD. Both were previously "set it in the dialog".

### Close without saving, and OutJob runs that wrote nothing

Two handler changes. Neither adds an identifier this codebase has not
already called, so the risk is behavioural rather than a halted loop.
Run both on a scratch project, never a client one: the first one is
built to throw edits away.

| Changed | What is unmeasured | How to check |
|---|---|---|
| `Proj_Close` with `save=false` clears each loaded member's modified flag before closing, without reading it | MEASURED on this build, local scratch project: the tab showed the sheet modified, the close raised no prompt, `attempts` was 1, and the file on disk was byte-identical afterwards. On the previous build the clear was gated on a read that returned False, and the close prompted. A managed project is untested | On a managed project, edit a sheet without saving, then `proj_close(project_path=..., save=False)`. Record whether a prompt appears |
| If a prompt appears anyway, `proj_close` answers it: Save None, then OK once the title reads "Confirm Not Saving" | The sequence was MEASURED on the previous build with `app_invoke_element`. The tool running it has not run live, because on this build the prompt did not appear | Only reachable where the step above still prompts. The reply then carries `prompts_answered` |
| It presses nothing when the prompt lists a document outside the project | Unmeasured | Do not arrange it on a project with real work open |
| `App_GetActiveDocument` and `Proj_GetDocuments` put a path in `file_path` | MEASURED: the previous build reported the bare file name from both, and this build reports absolute paths from both | Done |
| A close without saving that stays open is retried once | MEASURED on the previous build, and misread at first: `attempts: 2` on an unmodified scratch project was not the retry doing its job. The first close had closed a different project, the focused one | See the next row |
| `Proj_Close` focuses the named project before closing, refuses when it cannot, and stops without retrying when anything else closes | MEASURED on the previous build: `CloseObject` given a project's full path closed the FOCUSED project instead, and nothing reported it. This build's guard is unmeasured | Open two scratch projects, each with a loaded sheet. Focus a sheet of the first, then `proj_close` the second: only the second may close, and `closed_instead` must be empty. Then `proj_close` a project with no loaded document: it must refuse and close nothing |
| `Proj_RunOutJob` replies `process_issued`, and the Python tools decide `success` from the output folder | Nothing Altium-side | Run a container with its outputs switched off: `proj_run_outjob` must return `success: false` with a `reason`. Run one that writes: `files_written` must be above zero |

---

## Gather these before you start

Each step wants a particular document open or a particular file on
disk, and none of it is interesting to discover halfway through. Step 5
in particular needs a STEP model, which is not something to go looking
for mid-session.

| Step | What must be open, or on disk |
|---|---|
| 0, 1 | Altium running with `Altium_API` loaded and the loop started |
| 2 | a SchLib, with a component selected |
| 3 | a SchLib |
| 4 | a PCB whose active variant has Not-Fitted parts |
| 5 | a PcbLib with a footprint, plus a `.step` file |
| 6 | a PcbLib, plus a KiCad `.kicad_mod` carrying `B.SilkS` text |
| 7 | a SchLib for the pins, and a schematic sheet for the power ports |

Steps 4 and 5 write to the design. Take an `app_checkpoint` first, or
work on a copy. Everything else either reads or builds new library
objects you can delete afterwards.

---

## 0. Confirm what is actually loaded

```
app_ping
```

Expect `altium_script_version` = `2027.01.02.4`, `version_match` =
`true`, and `mcp_server_version` = `0.8.10.dev0`.

Those are two different versions and they fail differently.
`altium_script_version` is the Pascal that Altium compiled;
`mcp_server_version` is the Python package answering the call. A wrong
Pascal version means a stale deploy. A wrong package version means the
installed wheel is not this tree, so the tools themselves differ from
what this document describes.

A mismatch means Altium is still running an older compiled copy.
Reload the script project (**File > Run Script**, pick the project,
or close and reopen it) and ping again. Do not interpret any later
result until this matches: a stale script produces failures that look
like defects in the new code.

**No answer at all is a different failure with a different fix.** A
mismatch means the wrong script is running; a timeout usually means no
script is running. Altium's process being alive proves nothing here,
since the polling loop can be stopped while Altium itself is fine. That
was the state of this machine while this document was written.

Read `last_fault.json` in the workspace directory rather than guessing.
The bridge writes a diagnosis and numbered steps there, and tells the
three cases apart:

| `fault` | What it means | Fix |
|---|---|---|
| `dead_loop` | no response and no heartbeat | dismiss any Altium error dialog, Stop, relaunch |
| `stuck_handler` | keep-alives answered, one command never returned | Stop, relaunch |
| `corrupt_response` | Altium crashed mid-write | retry once, the bad file is already removed |

Stop is the red button in the Script IDE (**Run > Stop**, `Ctrl+F3`,
or `Ctrl+Pause` if it is truly hung). Relaunch is **File > Run
Script... > Altium_API > Dispatcher.pas > StartMCPServer**.

Leftover `request_*.json` files in the workspace are a symptom of this,
not a cause: they are calls the loop never picked up. They are harmless
and the next healthy loop consumes them.

---

## 1. Pure logic, no document needed

`RunSelfTest` is no longer listed in the Run Script dialog. It carries a
dummy argument like every other internal routine, so the dialog offers
the one thing a user does: start the bridge. To run the self test,
temporarily drop the argument from `Procedure RunSelfTest(Dummy : Integer)`
in `SelfTest.pas`, reload the project, and pick it from the dialog.

It also ends in `ShowMessage`, so it cannot be reached over the bridge
without splitting the summary out first.

Expect `Failed: 0`. The log is written to the workspace directory.

This runs 27 assertions over `StrToIeeeSymbol`, `IeeeSymbolToStr` and
`StripChar` inside Altium's own engine. The values match what
`tests/test_cross_validate.py` pins against the FPC-compiled originals,
so a failure here means DelphiScript disagrees with Free Pascal. That
is the gap this step exists to close.

**If it fails:** the log names the assertion. Report the text; the
converters are in `scripts/altium/Utils.pas`.

---

## 2. Pin edge decorations (task #20)

Needs a SchLib open with a component selected.

```
lib_add_pins(pins=[
  {"designator": "1", "name": "RESET", "x": -300, "y": 0,
   "symbol_outer_edge": "dot"},
  {"designator": "2", "name": "CLK",   "x": -300, "y": -100,
   "symbol_inner_edge": "clock"},
])
```

Then **look at the symbol**. Pin 1 must carry an inversion bubble at its
outer end; pin 2 a clock wedge at the body end.

The returned `added` count says how many pins were created, not how they
were drawn, so it cannot confirm this. Render or view it.

**What is actually being tested:** whether `Symbol_OuterEdge` /
`Symbol_InnerEdge` are settable on a pin from `SchObjectFactory`
*before* `AddSchObject`, and whether assigning an Integer to those
enum-typed properties behaves the way `Pin.Orientation` does. Step 1
already proved the value mapping.

**The two failure shapes, and why the assignment is deliberately not
wrapped in `Try/Except`:**

* the property exists but rejects the value: the dispatcher catches it
  and answers `INTERNAL_ERROR: Unhandled exception processing:
  library.add_pins`. The loop keeps running.
* the property name is not real: an undeclared identifier faults where
  `Try/Except` cannot reach, and the polling loop stops. Recover with
  Detach and `StartMCPServer`.

Guarding the assignment would turn both into a silent success that adds
undecorated pins, which is the one outcome this step could not tell
apart from working. That is also why this step is early: it is the
first thing here that can halt the loop.

---

## 3. Filled IC bodies (task #28)

```
lib_create_ic_symbol(...)          # any part
```

The body rectangle must be **filled Altium light-yellow**, not a bare
outline. This is discipline rule 17, and it has been silently unmet:
the tool sent `AreaColor 8454143` and the bridge discarded it because
`IsSolid` was pinned False.

Then confirm the no-fill path still works:

```
lib_create_passive_symbol(kind="resistor", ...)
```

That sends `fill_color=-1`, the documented no-fill sentinel, and its
body must stay **unfilled**. `-1` is also the parameter's default, so it
arrives on nearly every call; treating it as a colour would turn every
symbol rectangle solid.

---

## 4. DNP paste exclusion (task #26)

**This edits the board.** Work on a copy, or `app_checkpoint` first.

Needs a PCB with a variant that has Not-Fitted parts.

```
pcb_apply_dnp_paste_exclusion(dry_run=True)
```

Check the designator list matches `audit_variant_not_fitted`. Then:

```
pcb_apply_dnp_paste_exclusion()
pcb_get_pad_properties(designator="<one of them>")
```

`paste_mask_expansion` must be negative.

A negative expansion is necessary but not sufficient. Only the artwork
proves the fab outcome:

```
proj_generate_fab_package(...)
```

Open the paste layer and confirm those apertures are **absent**. Then
restore, passing back the designators the apply reported in `items`:

```
pcb_apply_dnp_paste_exclusion(designators=["<from the apply reply>"],
                              restore=True)
```

Regenerate and confirm the apertures come back.

**Restore will refuse a bare `restore=True`**, and that refusal is the
behaviour to verify, not a defect. Resolving a restore from the current
variant is only correct while the variant has not changed since the
apply; when it has, a component excluded under the old variant keeps
its aperture suppressed and nothing says so. Check that the refusal
names both the way forward and `use_current_variant`, which is the
explicit opt-in to the old resolve-from-the-variant behaviour.

After a restore, `paste_mask_expansion` reads **0**, which is what a
successful restore looks like and not a separate failure. The field is
always present; `PCB_GetPadProperties` initialises it to 0 and only
substitutes the real value when the pad cache is manual. Restore sets
the cache back to invalid, so the design rule drives the aperture and
the reported number falls to 0.

A pad that was never excluded also reads 0, so this distinguishes
applied from not-applied, not restored from never-touched. The artwork
is what settles that.

Check a **bottom-side** DNP part too if the board has one:
`Pad.TopXSize` is the top-layer size and drives the expansion for both
sides.

---

## 5. 3D model placement (task #27)

The highest-risk item. All three properties are documented on
`IPCB_ComponentBody`, but only `MoveByXY` has ever been exercised here,
and on a different object type. See the note under the risk table for
which of the three is actually unproven.

```
lib_link_3d_model(component_name="<fp>", model_path="<...>.step",
                  offset_z=40, rotation_z=90, offset_x=10)
```

Read the `applied` object in the reply first: `standoff_height`,
`rotation_z`, `offset_xy`. Each assignment is individually guarded, so
one property failing does not fail the call.

All three must read `true` for the call above. They mean "this was
applied", not "this was accepted": the handler skips a property whose
value is 0, so a `false` is either a rejection or a value you did not
pass. Keep every argument non-zero while verifying, or the two cases
are indistinguishable. `offset_xy` covers `offset_x` and `offset_y`
together and reads `true` if either is non-zero.

Then open the 3D view: the body should be lifted, turned and nudged.

**Units:** the tool documents mils and applies `MilsToCoord`. A body
that moves 25.4x too far means the property wanted different units.

`rotation_x` / `rotation_y` are accepted and deliberately not applied,
because the API gives the body a planar rotation only. If a live session
finds an X/Y tilt property, revisit the docstring then.

---

## 6. Mirrored bottom-side text (task #21)

Lowest risk of the set. `MirrorFlag` is already written by `PCB.pas` and
read by `Audit.pas`; only the call site is new.

Import a footprint carrying `B.SilkS` text, then:

```
audit_find_mirrored_pcb_text
```

Expect **zero** violations. Before this change the importer produced
`bottom_overlay_text_is_not_mirrored` on every such item, i.e. output
this server's own audit rejected.

---

## 7. Enumerated words map to the right Altium enum (task #33)

This covers what `tests/test_enum_vocabularies.py` cannot. That test
proves every advertised spelling has a branch in the `StrTo*` converter.
It cannot prove the branch assigns the enum member the word names,
because the ordinals only exist inside Altium.

The failure is silent. Each converter ends in an `Else` that picks a
default, so a wrong or missing branch yields Passive, or a supply Bar,
with no error reported.

Place four pins with different electrical types, then read them back:

```
lib_add_pins(pins=[
  {"designator": "1", "name": "VIN",  "x": -300, "y":    0,
   "electrical_type": "power"},
  {"designator": "2", "name": "NRST", "x": -300, "y": -100,
   "electrical_type": "open_collector"},
  {"designator": "3", "name": "SDA",  "x": -300, "y": -200,
   "electrical_type": "io"},
  {"designator": "4", "name": "OUT",  "x": -300, "y": -300,
   "electrical_type": "output"},
])
lib_get_component_details(...)
```

Each pin must report the type it was given. All four reading `passive`
means the string never matched and every one took the default;
`open_collector` alone reading `passive` means the underscore handling
is the part that broke.

Then one power port per glyph:

```
sch_place_power_port(text="GND",  style="gnd_signal", x=1000, y=1000)
sch_place_power_port(text="+3V3", style="bar", x=1400, y=1000,
                     orientation=1)
```

`orientation=1` on the rail is required. The style-based default sends
`bar` and `wave` down with the grounds, so a VCC bar drawn without it
points down and looks like a ground symbol.

Look at the sheet. A signal-ground glyph and a rail bar are visually
distinct; two identical bars mean `gnd_signal` fell through to the
`ePowerBar` default.

---

## 8. ERC violations name the objects they are about

**`proj_run_erc()`, then `proj_get_erc_violations()`**

On a project that reports violations, every entry should now carry
`related_objects`, each with a `kind`, a `document` and a `cross_probe`
string.

This is the step that decides whether the tool is usable at all. A
violation reported as a category and a sheet name cannot be acted on:
the only safe response to "floating input pin, somewhere on this sheet"
is to do nothing, because a NoERC marker placed by guesswork silently
suppresses a real disconnection and is worse than the warning it clears.
`cross_probe` is what Altium itself uses to jump to an object, so it is
what identifies the specific pin or net.

Compare against the Messages panel: the objects listed there for a given
violation should match `related_objects` for the same index.

**Expect `related_object_count` to be non-zero** for floating-pin and
unconnected-object violations. Zero across every violation means
`DM_RelatedObjects` returned nothing in this build, which is a different
outcome from the call faulting, and is why the count is reported
separately from the list.

**If it fails:** the risk here is `DM_PrimaryCrossProbeString`. It is
declared on `IDMObject`, the base every related object implements, so it
should be safe on all of them, but that is reasoned from the reference
rather than measured. An undeclared identifier faults where `Try/Except`
cannot catch it and halts the polling loop, so a dead loop right after
calling this tool points at that call. `Gen_GetErcViolations` is in
`scripts/altium/Generic.pas`.

---

## 9. Reading a symbol's pins no longer faults (task #34)

Needs a SchLib open.

```
lib_get_pin_list(component_name="<a symbol in that library>")
```

Expect a pin list. Then call it again with no `component_name` and a
symbol selected in the editor, which must also work.

**This one is a fix for an observed crash, not a new feature.** The
deployed script answered
`Undeclared identifier: SchIterator_Create` and stopped the polling
loop. The identical call appears ten times in `Library.pas` and works
everywhere else; the difference was where the component came from.
Every working reader fetches it through `GetState_SchComponentByLibRef`
or a SchLib iterator, while this one used the editor's
`CurrentSchComponent` directly. DelphiScript narrows an interface at
iterator-return, and a component obtained any other way does not carry
the methods.

So this step is really asking one question: does resolving through the
library make the iterator available? If it does, the explanation holds.

`component_name` is the other half of the fix. Reading a symbol's pins
used to depend on, and disturb, whatever the editor had selected, which
is why exporting one symbol could change which symbol later calls saw.

**If it fails with the same identifier**, the narrowing explanation is
wrong. Say so rather than trying variations: that reasoning came from
comparing call sites, not from proving the mechanism, and the next step
would be to instrument rather than guess again.

**If it fails with a different identifier**, that is a second undeclared
name in the same function and the message will say which.

---

## Step 9: the multi-part scope suffix actually switches part

Reported in GH #11 against a 4-part TPS23881B, with numbers. The `@N`
suffix parsed and reached the part-switch code, and the switch itself
did nothing: `Component.CurrentPartID := N` takes the value, the
editor's part spinner does not move, and the SchLib iterator follows
the DISPLAYED part. So `obj_query` returned part 1's pins whatever the
scope said, and with the spinner moved by hand the suffix was ignored
outright. Nothing errored in either direction.

The fix drives the editor's own command, `SCH:NextComponentPart`, and
reads `GetState_CurrentSchComponentPartId` back after each step. Both
appear in two independent scripts under `reference/`, so neither is a
guess, but neither has run from this codebase.

Open a multi-part SchLib and, with the editor showing part 1:

    obj_query  scope lib_component:<NAME>@2  kind ePin
    obj_query  scope lib_component:<NAME>@3  kind ePin

Each must return that part's own pin count, and every returned pin must
carry the matching `OwnerPartId`. Then the sharper test: switch the
spinner to part 3 by hand and query `@1`. It must return part 1.

**Two ways this fails quietly.** If
`GetState_CurrentSchComponentPartId` is undeclared, the polling loop
halts, which is loud. If it returns -1 instead, the stepping is skipped
by design and the behaviour is exactly the bug being fixed: the same
wrong answer, no error. So a run that still returns part 1 is not
evidence the command is wrong, it is evidence the part id could not be
read. Report which.

The loop is bounded by `PartCount` because the command wraps at the
last part. A target that can never be reached leaves the editor moved
but not where asked, so check the spinner afterwards.

**Part 1 goes a different way, new in the previous build.** The command only
steps forward and stops at the last part, so from part 3 there is no
step back to part 1, and `@1` read whichever part was on screen.
`@1` now selects some other component in the library and then this
one again, which reopens it on part 1, and checks the pins it can see
afterwards. None of that has run in Altium. Three checks:

* Spinner on part 3 by hand, query `@1`. Part 1's pins, and the
  spinner on part 1 afterwards.
* The same in a library holding only that one component. It must
  refuse and say in `next_step` that there is no other component to
  reselect from, not answer with part 3's pins.
* A scope with no suffix at all, `lib_component:<NAME>`, with the
  spinner on part 2. It now reads part 2, the part on screen, and
  leaves the spinner where it was. It used to be treated as `@1`.

---

## 10. UNC paths survive the trip (task #44)

This release deletes the vestigial second unescape
(`StringReplace(x, '\\', '\', -1)`) from all 94 path-taking handlers.
`ExtractJsonValue` already unescapes the JSON, so the second pass was a
no-op for local paths and stripped one leading backslash from UNC
paths: `\\server\share\lib.SchLib` arrived as
`\server\share\lib.SchLib` and failed as a missing file.

No new identifiers are involved, only deletions, so the compile risk
is nil; what needs proving is the behaviour. From a machine with any
reachable share (an admin share like `\\localhost\C$\...` works):

    lib_get_components  library_path \\localhost\C$\<path-to-any>.SchLib

Before the fix this fails with a file-not-found flavoured error;
after it, the library opens and lists components. Local absolute paths
must keep working unchanged, which step 9's queries already exercise.

`tests/test_no_double_unescape.py` pins the site count at zero from
now on, so this is a one-time verification, not a recurring step.

## 11. Copy and rename actually change the library

Reported against the previous script build: `lib_copy_component` and
`lib_rename_component` both answered `success:true` while the component
count did not move, the copy's `new_name` resolved nowhere, and the
renamed part was still there under its old name.

`AddSchComponent` overrides `LibReference` with an auto-generated
`Component_<N>` on the second and later additions to a SchLib in one
session, so an assignment made before the add does not survive it.
`Lib_CreateSymbol` already re-asserts after the add for this reason;
these two did not. No new identifiers are involved, so the compile risk
is nil, and what needs proving is the behaviour.

On a scratch library, with a symbol that is not the first added this
session:

    lib_copy_component    source_name <existing>  new_name COPY_PROBE
    app_save_all
    lib_get_components    library_path <the same library>

`COPY_PROBE` must appear, and the count must be one higher. Then:

    lib_rename_component  component_name COPY_PROBE  new_name RENAME_PROBE
    app_save_all
    lib_get_components    library_path <the same library>

`RENAME_PROBE` must appear, `COPY_PROBE` must be gone, and the count
must be unchanged.

**Save before reading.** `lib_get_components` reads the FILE, so without
the save these steps can only fail. And `verified:true` is not evidence
of anything on disk: the handlers verify through `LookupLibComponent`,
which returns the component this session last created or renamed by
name, whether or not the library holds it.

**What the previous builds did, live.** Copy and rename both answered
`verified:true`, the library was saved, and the file kept the old name
and never gained the copy. Each first asked whether the new name already
existed, through the lookup that reopens the library on a miss, and a
miss is the normal answer. The reopen saved, closed and reopened the
library, so the handler went on to edit a component in a closed
document, and every later save wrote the reopened library without the
edit. `lib_batch_rename`, which never asks, persisted on the same
scratch library. The existence checks now use a lookup that cannot
reopen. That is the change these steps test.

Note that `part_count` from `lib_get_components` is not evidence of
anything here. It comes from the CompInfoReader, which has been measured
reporting 2 for a symbol created single-part whose every pin carries
`OwnerPartId 1`, while `lib_get_component_details` reported 1 for an
identically created symbol.

## 12. Deleting a project variant

`DM_RemoveProjectVariant` ran live on AD 26.11.1.5 (step 42): a scratch
variant with one entry was deleted, `verified` true, `entries_removed`
1, and the loop kept answering.

Deleting a populated variant still destroys the decisions in it. They
can now be rebuilt from this bridge, one part at a time, with
`proj_set_component_variation` (step 42), but nothing records them
first, so list them with `proj_list_variants` before deleting.

**Work on a copy of a project, or take an `app_checkpoint` first.**

Create a throwaway variant in the Variant Management dialog, then:

    proj_list_variants
    proj_delete_variant   variant_name SCRATCH_VARIANT
    proj_list_variants

The reply must carry `verified: true`, `variant_count_after` one lower
than before, and `entries_removed`. The second listing must not contain
the name. If the loop stops answering instead, the identifier is not
declared in DelphiScript and the reference is wrong about it; say so
and the tool comes back out.

Then check the refusals, which cost nothing: a name that does not exist
must return `VARIANT_NOT_FOUND` and change no count, and an empty
`variant_name` must return `MISSING_PARAMS`.

`proj_set_active_variant` changed in the same release and is cheap to
check alongside. It used to report success on the strength of the name
existing, without asking which variant was actually current afterwards.
Switch to a variant and confirm the reply carries `verified: true`;
the failure reply now names `current_variant` so a switch that did not
take is distinguishable from one that did.

## 13. obj_modify stops reporting writes it did not make

Measured on a live project: `obj_modify` was asked three times to set a
sheet symbol's `FileName`, answered `matched:1, saved:true` each time,
and wrote nothing. The property is readable and had no case in the
writer, so each attempt was recorded as an unknown name in a diagnostic
buffer that only `batch_modify` ever rendered. Nothing in the reply
distinguished it from a real one, and an operator spent a session
working around a rename that had never happened.

`matched` counts what the FILTER selected. It never said anything about
whether a write landed. Every modify reply now carries `properties`
and an explicit `success`.

The cheapest check needs no sheet symbol at all. On any open schematic:

    obj_modify  object_type eNetLabel  filter <anything that matches one>
                set NotAPropertyName=1

That must come back `success:false` with `NotAPropertyName` under
`properties.unknown`, and `matched` may still be 1. Before this release
it returned `matched:1, saved:true` and nothing else.

Then the real one, on a sheet symbol whose child sheet you do NOT mind
re-pointing, or on a scratch copy of a project:

    obj_query   object_type eSheetSymbol  properties Filename,UniqueId
    obj_modify  object_type eSheetSymbol  filter UniqueId=<the id>
                set Filename=SOMETHING_ELSE.SchDoc
    obj_query   object_type eSheetSymbol  properties Filename,UniqueId

The reply must be `success:true` with an empty `properties.unknown`,
and the second query must show the new text. A write that does not
stick now reports under `properties.failed`, because the setter reads
the label back rather than trusting the assignment.

**This re-points a symbol, it does not rename a sheet.** The filename
lives in three places: this label, the file on disk, and the project's
document list. Only Altium's **Sheet Symbol Actions > Rename Child
Sheet** does all three, and it keeps the symbol's `UniqueId`, which is
the project's handle for that sheet instance. Deleting and re-placing a
symbol issues a new id, and the next Update PCB then proposes
delete-and-re-add for every component on the sheet instead of matching
them.

## 14. Polygon pour options, and the PCB writer that never reported

Three properties this codebase has never written, so this carries the
undeclared-identifier risk in full. They are declared on `IPCB_Polygon`
with both accessors:

    Property RemoveDead : Boolean Read GetState_RemoveDead
                                  Write SetState_RemoveDead;

and the same shape for `RemoveNarrowNecks` and `RemoveIslandsByArea`.
Reported from a live board as "not an exposed property on this API",
which was a fair reading of a modify that answered `matched:2` and wrote
nothing.

**Nothing here repours.** These decide what the NEXT pour produces, so
the copper does not change until `pcb_repour_polygons` runs. Check the
flag first and the pour second, or a working change looks like a failed
one.

    pcb_get_polygons
    pcb_modify_polygon  index 0  remove_dead true
    pcb_get_polygons

The reply must carry `changed: ["remove_dead"]`, `modified: true` and
`repour_needed: true`. Then repour and confirm the dead copper goes.

Set it back to `false` afterwards and confirm `changed` names it again:
a handler that ignored the value and always wrote true would pass the
first half on its own.

Two refusals, which cost nothing and are the point of the release:

    pcb_modify_polygon  index 0  hatch_style Horizontal
    pcb_modify_polygon  index 0  net NO_SUCH_NET

Both must come back with `success: false` and the field named under
`not_applied`. `Horizontal` was documented by the tool and handled by no
branch, so it changed nothing and reported success; a net name that
matches nothing did the same.

The PCB property writer also reports now, so the generic route says so
too. On any board:

    obj_modify  object_type ePolyObject  set NotAProperty=1

must come back `success:false` with the name under
`properties.unknown`. Before this it returned a bare `matched` count.

## 15. A STEP model straight onto the board, and a read that stopped moving focus

Two things from one session, and the second is why the first took so
long to diagnose.

**THIS TOOL HAS ALREADY CRASHED ALTIUM ONCE.** The first build set
Layer, x, y and StandoffHeight on the body before adding it to the
board, and the PCB editor crashed: a property setter reaching for state
that an owning board provides. It also assigned x and y directly, where the reference and
`Lib_Link3DModel` both use `MoveByXY` after the add.

Both are corrected: add, register, then Layer, then MoveByXY, then
StandoffHeight. Treat this step as unproven all the same, and take an
`app_checkpoint` before running it.

**`pcb_place_3d_body`** puts a STEP model on the open PcbDoc as a free
3D body, which is Altium's Place > 3D Body > Generic STEP Model. Until
now `lib_link_3d_model` was the only STEP importer in the toolset and it
writes into a `.PcbLib` footprint, so putting a fixture or a
device-under-test on a board meant inventing a library, authoring a
footprint, placing it and deleting all of it again. The call sequence
here is the one `Lib_Link3DModel` already uses, minus the footprint
binding, so every identifier in it is exercised by shipped code.

On a scratch board, with any `.step` to hand:

    pcb_place_3d_body  model_path <path>  x 1000  y 1000  standoff_height 100
    obj_switch_view    3d

The reply's `x` and `y` are READ BACK from the placed body rather than
echoed. Confirm `standoff_applied` is true, then look: the body must be
visible and sitting 100 mils proud. `rotation_applied` is always false
and says why in `note`.

Then the refusals, which cost nothing:

    pcb_place_3d_body  model_path C:\nope.step
    pcb_place_3d_body  model_path <a .txt file>

The first must be `FILE_NOT_FOUND` and the second `MODEL_LOAD_FAILED`.
They are separated on purpose: the path is checked before anything is
created, because `ModelFactory_FromFilename` on a missing file returns
Nil and leaves an orphan body behind.

**The focus fix has no visible output, so check it by its absence.**
Nine read-only library actions used to leave the active document on the
library they read, because focusing it is the only way the PCBServer and
SchServer accessors will answer about it. Measured: `lib_probe_footprint`
silently focused a PcbLib, and the `obj_switch_view 3d` that followed
switched the LIBRARY into 3D. The board looked untouched and the model
looked absent.

With a PcbDoc focused:

    lib_probe_footprint  library_path <some .PcbLib>  footprint_name <one>
    app_get_active_document

The active document must still be the PcbDoc. Try it with
`lib_search`, `lib_get_component_details` and `lib_audit_styles` too;
all nine are listed in `LibActionIsReadOnly`.

Then confirm the opposite, which is the half that could regress
silently: library WRITES must still leave the library focused, because
authoring is a sequence of calls against a current component.

    lib_set_current_component  <a symbol>
    lib_add_pins               <a pin or two>

The pins must land on that symbol. If they land nowhere, the restore has
been applied to writes and the authoring flow is broken.

## 16. A region's Kind, and board cutouts

Reported from a live board as "the Board Cutout flag on a Region isn't
reachable through this API". It is:

    Property Kind : TRegionKind Read GetState_Kind Write SetState_Kind;

and it had simply never been exposed, which is the third instance this
release of a property being called absent because a reply said nothing.

The five identifiers are attested rather than assumed: four independent
scripts in `reference/` COMPARE against `eRegionKind_BoardCutout`,
`_Cutout`, `_Copper`, `_NamedRegion` and `_Cavity`, so they exist in
DelphiScript. None of them ASSIGNS one, so the write is unproven in the
way `StandoffHeight` is. Read first, and take an `app_checkpoint` before
writing.

Words, not numbers, in both directions. The ordinals are undocumented,
and publishing one invites a caller to write it back.

On a board with an existing cutout:

    obj_query   object_type eRegionObject  properties Kind,Layer

At least one region must come back `board_cutout` or `cutout`. If every
region reads `unknown`, the comparison is not matching and the write
below must not be attempted.

Then, on a scratch region you do not mind losing:

    obj_modify  object_type eRegionObject  filter <one region>
                set Kind=board_cutout
    obj_query   object_type eRegionObject  properties Kind

It must read back `board_cutout`, and the board outline must show the
hole. An unknown word is refused rather than ignored:

    obj_modify  object_type eRegionObject  filter <one>  set Kind=nonsense

must come back `success:false` with `Kind` under `properties.unknown`.

---

## 17. Writing a component's UniqueId (highest risk in this release)

`sch_set_component_unique_id` and `sch_replicate_component` both assign
`ISch_Component.UniqueId`. Nothing in this repository wrote it before,
and **no independent script in `reference/` writes it at all**, so the
identifier is unattested. It is guarded with `Try/Except`, which is no
guard: an undeclared identifier is not catchable in DelphiScript, so if
the name is wrong the modal takes the polling loop down.

It also carries a second risk that has nothing to do with whether the
call works. **A UniqueId is the project's handle for a component.** Give
one the wrong value and the next Update PCB stops matching that part and
proposes delete-and-re-add for it instead, taking its placement and
routing with it. That is a worse outcome than the tool failing.

**Work on a copy of a project.** An `app_checkpoint` does not cover the
PCB side of this.

Read one first, so there is something to put back:

    obj_query   object_type eSchComponent  filter Designator=<one>
                properties UniqueId

Then write the same value back to itself, which is the only edit here
that cannot lose anything:

    sch_set_component_unique_id  designator <the same>  unique_id <what it read>

The reply must carry `success: true` and `unique_id_after` equal to what
was asked. If the loop stops answering instead, the identifier is not
declared and the tool comes back out.

`success: false` with `unique_id_after` different is the OTHER outcome
worth knowing: the call worked, Altium declined the assignment and kept
its own id. That is a real answer, not a failure of the bridge, and it
is what the comparison was added to surface.

Only then try a component you do not mind re-annotating, and check with
`proj_compare_sch_pcb` that the PCB still matches before and after.

## 18. Moving a pin to another sub-part

`lib_set_pin_owner_part` writes `OwnerPartId`, which two independent
scripts in `reference/` also write, so unlike step 17 the identifier is
attested and the risk is behavioural rather than declarative.

The contributor stated plainly that this tool has never executed against
a live Altium. Two things are worth checking because they fail quietly:

    lib_get_pin_list        component_name <a multi-part symbol>
    lib_set_pin_owner_part  component_name <the same>  pin_designators "3, 12"
                            owner_part_id 2
    lib_get_pin_list        component_name <the same>

Both pins must come back with `owner_part_id` 2, and the count in the
reply must be 2 rather than 1. The spaced form is deliberate: `"3, 12"`
used to match nothing and report `count: 0` as a successful no-op.

Then the bound, which is the one that corrupts rather than refuses:

    lib_set_pin_owner_part  ...  owner_part_id 99

must be refused. An id above the symbol's `PartCount` is accepted by the
assignment and maps to no displayable part, so the pin vanishes from
every sub-part view while the library still contains it.

`owner_part_id 0` is Part Zero and is always legal: the pin is shared
across all parts. Confirm it reads back as 0 rather than being treated
as an error.

Save with `app_save_all` and reopen the library before trusting any of
it. A library edit is real in memory and absent from disk until then.

## 19. The layout model read

`pcb.get_layout_model` reads a whole board for the new placement and
routing engines, one section per call, in Altium's internal units. It
only reads, so the cost of a mistake is a wrong or missing field, except
for one class of mistake: these identifiers are read here and are NOT
used anywhere else in this codebase. Altium's own example scripts read
them the same way, which is why they are expected to work, but an
undeclared one stops the polling loop:

| Identifier | Where |
|---|---|
| `IsKeepout` on any primitive | copper section |
| `StackShapeOnLayer`, `XStackSizeOnLayer`, `YStackSizeOnLayer`, `StackCRPctOnLayer`, `XPadOffset`, `YPadOffset` | pads section |
| `MidShape`, `MidXSize`, `MidYSize`, `BotShape`, `BotXSize`, `BotYSize` | pads section |
| `Region.HoleCount`, `Region.Holes[i]` | copper and components sections |
| `Fill.Rotation` | copper section |
| `Pad.IsPadRemoved(Layer)` | pads section |
| `Via.IntersectLayer(Layer)`, `Via.SizeOnLayer(Layer)` | copper section |
| `Obj.Polygon`, and that polygon's `Name` and `Net` | copper section |
| `GetState_IsTenting_Top`, `GetState_IsTenting_Bottom`, `SolderMaskExpansionFromHoleEdge` and `GetState_Cache` on a pad (read elsewhere only on vias) | pads section, `LmMaskJson` |

Open any board and run each section in turn, the riskiest first:

    pcb.get_layout_model  section=pads     limit=50
    pcb.get_layout_model  section=copper   limit=50
    pcb.get_layout_model  section=board
    pcb.get_layout_model  section=components
    pcb.get_layout_model  section=rules
    pcb.get_layout_model  section=classes

Each must answer. Then check the values against the board, not just
that they arrived:

* A through-hole pad lists copper on every signal layer, a surface pad
  on its own layer only, and sizes divided by 10000 match the pad's
  properties in mils.
* A rounded-rectangle pad carries its corner percentage.
* On a board with internal planes, `board` lists `split_planes`, each
  with its layer, its net and its regions. A plane's net is read from
  there because `LayerObj.Net` on a stack layer faulted live as an
  undeclared identifier. `pcb_set_plane_net` reads and writes that same
  `LayerObj.Net`, so expect it to stop the polling loop the same way
  until it is changed; do not run it on a board in use.
* A part known to be locked reports `locked: true`.
* On a board with poured polygons, a poured region or track in the
  `copper` section carries `pour` (the polygon's name) and `pour_net`
  (its net), and a region's `copper` flag is false for a polygon
  cutout.
* On a board whose vias have unused inner pads removed, a via's `sizes`
  lists every signal layer it spans, and on a removed layer the size is
  the hole size. A through-hole pad's copper entry for such a layer ends
  in `true`.
* Every pad and via carries `tent` (top, bottom), `from_hole` and
  `mask`. A via shown tented in its properties reads `tent` true on
  that side; a pad with a hand-set solder mask expansion reads it in
  `mask` (internal units, top then bottom), and `mask` is null on one
  that follows the mask rule. The sliver check counts on these: a board
  read by an older script says mask slivers were not checked.
* `pcb.get_layout_model section=copper limit=50 trace=true` answers as
  without `trace`, and `workspace/layout_trace.log` gains a line
  `copper offset=0 limit=50`, then per object its index, `kind=`, and a
  line before each of `owner`, `common`, `via sizes`, `region shape` and
  `polygon points` that the object reaches. Twice the copper read of a
  board crashed the scripting system (an access violation no Try can
  catch) with nothing to say which object it was on; with `trace`, the
  last line names it. Delete the file afterwards.
* The copper read narrows. `section=copper kinds=polygon` lists the
  board's pours and nothing else (compare the count with
  `pcb_get_polygons`), each with its `pts`, arcs as
  `[vx,vy,cx,cy,r,a1,a2]`; on a board of thousands of tracks it answers
  in about a second, where the unnarrowed read took most of a minute.
  `kinds=polygon layer=<a mechanical layer>` lists only the pours on
  that layer. Select two pours by hand: `kinds=polygon selected=true`
  lists exactly those two, and `offset=1 limit=1` the second. `kinds=pad`
  is refused `BAD_KINDS` and `layer=Nowhere` `UNKNOWN_LAYER`, before
  anything is read. Without the three, the read is unchanged: the same
  entries in the same order as before.
* The copper read reaches Mechanical17 and up (issue #149). Enable
  Mechanical17 and Mechanical21 and place a pour on each:
  `place_polygon_rect` answers with those layer names, not `Unknown`;
  `kinds=polygon` lists both, `layer=Mechanical21` exactly its pour,
  and `layer=BottomLayer` the same pours as before. Remove the pours and
  disable the two layers again.

---

## 20. Router output lands where the router put it

`pcb_place_vias` places a batch of vias in one call (`pcb.place_vias`),
and `pcb_place_tracks` now keeps decimals in coordinates and in width.
The router works on a grid finer than a mil and a rule set in mm is not
whole mils either: a 0.1 mm width is 3.937 mil, and parsed as an integer
it fell back to the 10 mil default.

On a scratch board, not a client's:

    pcb_place_vias  vias=[{"x": 1000.25, "y": 1000.5, "size": 12.5, "hole_size": 6.25},
                          {"x": 1100, "y": 1000, "size": 20, "hole_size": 10,
                           "net": "<a net on the board>"}]
    pcb_place_tracks tracks=[{"x1": 1000.25, "y1": 1100, "x2": 1200.75, "y2": 1100,
                              "width": 3.937, "layer": "TopLayer"}]

Both must report every item placed. Then read them back and compare,
not just the counts:

* The first via sits at 1000.25, 1000.5 with a 12.5 mil pad and a 6.25
  mil hole; the second carries its net.
* The track is 3.937 mil wide, not 10 and not 4.
* A via with an unknown layer name is counted in `failed` and named in
  `unknown_layers`, and the rest of the batch is still placed.

Then the tools that use them, on a public example board opened in Altium
(never a client's):

    pcb_autoroute        expect_file=<the board's full path>
    design_job_status    job_id=<from the reply>        until done
    design_job_result    job_id=<same>
    pcb_autoroute_apply  job_id=<same> expect_file=<same path>

* `pcb_autoroute` with another board focused answers with an error and
  starts no job.
* The job's `summary` reports completion, violations, routing layers, the
  planes it relied on and the pours that join a net. On a two-layer board
  with a ground polygon on each side, `pours` names both and the ground
  net has tracks only where a pour left it apart.
* `pcb_autoroute_apply` places exactly the `tracks` and `vias` counts the
  result lists, names the checkpoint it took, and when the job relied on
  pours answers `repoured: true` with the polygons repoured round the new
  copper (`repour=false` leaves them alone). `repour` counts them: a board
  with planes only answers `repoured: false` and zeros.
* Then `pcb_run_drc`: Altium's own count of clearance violations and
  unrouted nets should match the job's summary. A net joined by a pour
  that Altium leaves unjoined means its repour and the engine's differ
  (a thermal relief or a neck width): write down where.
  A difference is a finding about the engine's DRC or its board read;
  write it down with the rule it came from.

Then routing in rounds under a brief, on the same kind of board:

    pcb_route_brief      expect_file=<the board's full path>
    pcb_route_brief      expect_file=<same> add=[{"nets": [<a critical net>],
                         "layers": [<its pad layer>], "max_vias": 0,
                         "source": <the datasheet page you read>}]
    pcb_route_round      expect_file=<same>
    design_job_result    job_id=<from the reply>        once done
    pcb_autoroute_apply  job_id=<same> expect_file=<same>
    pcb_route_round      expect_file=<same>             the next round

* The first `pcb_route_brief` names the board's critical nets in
  `needed`, each with what to read; `pcb_route_round` before the brief
  answers `brief_needed` and starts no job.
* A brief entry naming a layer none of the net's surface pads is on, or
  a width under the board's width rule, comes back in `errors` and is
  not saved.
* The round's result routes only that round's nets, on the brief's
  layers, with no more vias than it allows; `review.picture` opens and
  shows them; `review.obeyed` lists the briefed nets.
* After the apply, the next round leaves the first round's copper as it
  is, and any track drawn by hand between the two rounds as well.
* A net blocked on purpose (a keep_out across its only way) comes back
  unrouted with `review.advice` options, each saying whether its trial
  routed it; applying the one that routes and running the round again
  routes the net.
* A round's tracks reach each surface pad straight along one of its axes
  and end on its centre; `review.findings` has no `pad_entry:` finding
  for a net the round routed, and any piece off the 45 degree grid comes
  back as an `angle:` finding.
* On a board with a radio (an antenna part, or a net named RF or ANT),
  `needed` names the feed; it is satisfied only by a sourced entry and an
  area of kind antenna that allows it. With the area set, the next rounds
  route every other net round it, and a pour already inside it comes
  back as an `area:` finding asking for a polygon cutout.
* A brief entry with `max_length` under the net's real length, or a
  `reference` net with no copper next to the route, gives a `length:` or
  `reference:` finding. `pcb_autoroute_apply` without `accept` answers
  `unanswered` and writes nothing; with `accept=[{id, reason}]` it
  writes, and lists the answer in `decisions`. Routing the same round
  again gives the same finding, which then needs no new answer.
* The Config tab's Routing discipline shows Enforced, Advisory and Off,
  with Enforced lit on a new workspace. Set to Advisory, a round with a
  critical net lacking an entry is routed, naming it in
  `routed_without_brief`, and `pcb_autoroute_apply` without `accept`
  writes and lists the findings in `unanswered`. Set to Off, neither is
  named. Every reply then carries `routing_discipline`. Back on Enforced,
  the next call refuses again, with no restart.
* The window has a Help button at the top right, after the version. With
  the AI client or the dashboard running, clicking it opens the help page
  in the browser, one tab per click: labelled pictures of each part of the window
  (picture included, with no dashboard running), then every setting.
  The dashboard serves the same page at `/help/config`.
* An entry with `apart_from` a noisy net (a switch node, a clock) and a
  `spacing` routes the net at least that far from the other's copper on
  each layer, measured in Altium with the measure tool; with
  `max_parallel` and `parallel_gap` set short, a run beside it comes back
  as an `apart:` finding.
* On a board with a switching regulator, `pcb_route_brief` with no
  changes lists its input loop in `loops_found`. Given as a loop with a
  `max_area` under its size, the next round's `review.loops` gives the
  area over the routed copper and a `loop:` finding; moving the input
  capacitor next to the chip and routing again clears it.
* A barrier round a mains net (or its net class) with a `creepage`
  routes every other net at least that far from it, measured in Altium.
  A low-voltage part placed closer gives a `barrier:` finding naming the
  layer; a board cutout drawn between the two, and the round routed
  again, clears the creepage finding but not a `clearance` one.
* An `assembly` rule with `via_to_pad` routes no via closer than that to
  any surface pad (the net's own included), and with `vias_under_parts`
  false none under a part's body; a BGA's or exposed pad's part still
  takes its vias. A pair of the round's parts closer than its part gap
  gives an `assembly:gap:` finding. An `orient` rule over a row of
  diodes turned unlike gives an `orient:` finding per odd one out, and a
  `pins` entry for a cathode on the wrong net names the pin.
* A clock entry with `terminate`, `driver` and a `max_stub`, routed with
  a load hanging off the line, gives a `termination:` finding naming the
  pad and its stub; routed as a daisy chain through the loads it does
  not. A `guard` of GND with a guard track on one side only gives a
  `guard:` finding. `apart_from` a net class with `max_broadside` gives
  an `apart:` finding for a track run over one of its nets on the next
  layer.
* A `pdn` rule for an MCU with its rails and `max_distance` gives a
  `pdn:` finding per power pin whose capacitor is further, and with
  `min_vias` per pin or return pad short of vias. `pcb_route_simulate`
  with what pdn and the capacitors' datasheet models runs ngspice and
  writes the rail's impedance to a result file; what impedance writes an
  openEMS model and script of the net (and runs it where openEMS is
  installed, else says how to install it).
* A second routing tool on the same board, with nothing changed between,
  starts at once: the board read is kept while its stamp (commands that
  wrote, object counts, part places) is unchanged. A write from any
  session, or a part moved by hand, makes the next tool read it again.
  On the Bluetooth Sentinel example (10,000 copper objects) a kept read
  answers without the wait of a full one.
* The board's tracks and arcs are read from Altium's own text of the
  board, the rest through the script. On a board with a pour, a plane and
  copper on Mechanical17 or above, a routing tool's board matches
  `pcb_get_copper` object for object; a script older than this one reads
  everything through the script, as before.
* A brief loop's nets are routed inside the loop's pads where they can
  be: a route that would go round the outside of the loop goes the
  inside way.
* An entry with an `impedance` and no width is refused, naming the width
  each allowed layer needs on the board's stack; `pcb_get_layer_stackup`
  reports the dielectrics the Layer Stack Manager shows, not 0.

Taking the routing up first, on a saved copy of a public example board:

    obj_count  object_type=eTrackObject  filter=InComponent=false|InPolygon=false|Layer=TopLayer
    obj_count  object_type=eTrackObject  filter=InComponent=true
    pcb_unroute  expect_file=<the copy's full path>

* The two counts differ from each other and from an unfiltered count:
  footprint copper and free copper are told apart. `obj_query` with
  `properties=Component,Locked,Kind` answers them all; `Kind` used to be
  refused as unknown.
* `pcb_unroute` reports tracks, arcs and vias removed. Afterwards
  `pcb_get_board_statistics` shows no free routing left, every footprint
  is intact (its pads and silkscreen drawn as before), polygons and
  keepouts are still there, and a track locked beforehand
  (`pcb_lock_net_routing`) is still there and counted in `kept_locked`.
* `pcb_unroute nets=["NOT_A_NET"]` answers with an error and removes
  nothing; with another board focused it refuses the same way.
* `obj_delete` with `items` of a board type (`eViaObject`,
  `filter=InComponent=false|Net=<a net>`) deletes them and reports a
  `results` row with the count; a board type with `scope=project` is
  reported as `scope_not_supported`, not skipped in silence.
  `obj_modify` with `items` takes the same board types.
* Undo (Ctrl+Z) in Altium after `pcb_unroute` puts the routing back.
* `obj_query object_type=eConnectionObject properties=Net,X1,Y1,X2,Y2,Layer1,Layer2`
  lists one row per ratsnest line, as many as `pcb_get_unrouted_nets`
  counts, each with both ends and their layers filled in.
* On a board whose nets are all joined (Altium's own DRC reports no
  un-routed net), `pcb_get_unrouted_nets` may still list stored lines.
  Read them with `properties=Net,IsRedundant,Mode` and note both values
  per line; then `pcb_get_unrouted_nets reanalyze=true` and note whether
  the count drops to 0. Both calls must answer: a halted polling loop here
  means the script engine does not know IsRedundant, Mode or
  ConnectivelyInValidate.

Placement next, on the same copy:

    pcb_autoplace        expect_file=<the copy's full path>
    design_job_status    job_id=<from the reply>        until done
    design_job_result    job_id=<same>
    pcb_autoplace_apply  job_id=<same> expect_file=<same path>

* `pcb_autoplace` with another board focused answers with an error and
  starts no job; a designator in `parts` that is not on the board is
  named in the error.
* The job's `summary` reports parts moved and fixed, wirelength before
  and after, and the engine's DRC count on the placed board. Locked
  parts and connectors, mounting holes and test points are not in
  `moves`.
* `pcb_autoplace_apply` answers `moved` equal to `expected` and names
  its checkpoint. Read the parts back: each sits at the whole-mil x, y
  and rotation the job listed, on the side it started on.
* Then `pcb_autoroute` and its apply as above, and `pcb_run_drc`.
  Component clearance violations Altium reports on the placed board
  that the job's summary did not are a finding about the placer's
  body outlines: write down the two parts.

---

## 21. Closing one document by its path

`app_close_document` closes the document it is given, found by its full
path, not whatever has the focus: `WorkspaceManager:CloseObject` acts on
the focused object and once closed a different project than the one
named. It calls `Client.CloseDocument`, which the reference scripts use;
nothing in this codebase called it before, so an undeclared identifier
here would stop the polling loop.

On scratch documents only:

1. Open two scratch boards; focus the FIRST.
2. `app_close_document file_path=<the SECOND's full path>`. It answers
   `closed: true`, the second is gone from `app_list_documents`, and the
   first is still open and still focused.
3. `app_close_document` on a path that is not open answers `NOT_LOADED`
   and closes nothing.
4. Place anything on the remaining scratch board without saving, then
   `app_close_document` on it: it answers `MODIFIED` and the board stays
   open. If the modified read misses the edit and Altium raises its save
   prompt instead, record it: the refusal is a floor, not a guarantee.
5. The same call with `discard_changes=true` closes it with no prompt,
   answers `discarded: true`, and the file on disk is unchanged (compare
   its hash before and after).

---

## 22. Board tools from a full board run

Nine findings from one board driven end to end. On a scratch board and a
scratch schematic only. Every Altium member below is declared in the
API reference or used by a working reference script; none is new to
Altium, so the risk is behaviour, not a halted loop. The two least
exercised are `BoardOutline.SetState_XSizeYSize` and
`Board.UpdateBoardOutline` (step 4).

1. **Filters refuse what they cannot apply.** `obj_delete
   object_type=eTrackObject filter="OnLayer('TopLayer')"` answers
   BAD_FILTER and deletes nothing; `obj_count` before and after agree.
   `obj_query object_type=eTextObject filter="IsDesignator"` answers
   BAD_FILTER with the hint `IsDesignator=true`, and with that filter it
   returns designators only, no pin-number or free texts.
2. **Text size.** `obj_query object_type=eTextObject
   properties="Text,Height,StrokeWidth,IsDesignator"` reads all four.
   `pcb_set_text_style height_mils=31.5 stroke_mils=3.94
   designators=["<one part>"]` answers `changed: 1` and the text reads
   back at those values; the designator is visibly smaller. Repeat with
   `obj_modify ... set="Height=40"` on a free text. `pcb_place_text
   height=31.5 stroke=3.94` reads back the same. A designator not on the
   board comes back in `not_found`.
3. **pcb_delete_object on a track's length.** Place a track
   (1300,1300) to (8250,1300) on a scratch layer and delete at
   (2000,1300): it goes, `distance_mils` near 0, `bbox_mils` is that
   track.
4. **Outline extents after a reshape.** `pcb_set_board_shape` to a
   larger rectangle, then `pcb_get_board_outline`: `bounding_rect`
   matches the vertices. `pcb_render_svg` shows the whole board. Then
   `app_ping` answers.
5. **audit_find_acute_angles returns.** On a board with long tracks it
   answers parseable JSON; each acute join is listed once.
6. **pcb_autoplace_silkscreen keeps clearance.** On a board with no Silk
   To Silk violations, the call answers `placed: 0` and every designator
   `already_clear`; DRC still shows none. Move one designator onto a
   neighbour's outline by hand: the call moves only that one, or lists it
   in `unplaced_designators` and leaves it where you put it. The reply
   names the rules its clearances came from. With `rotations=[0, 90]`
   a vertical designator that is clear at 90 is left alone, one at 45 is
   turned to 0 or 90 (counted in `turned`), and one nothing clears keeps
   its own angle and place.
7. **app_click_menu checks what it clicked.** `app_click_menu
   menu_path="Tools|Update From PCB Libraries"` (no ellipsis) either
   opens the update wizard or fails naming the item it found; it never
   reports ok with SI Setup Options open. `app_update_from_libraries
   launch="menu"` opens the right wizard.
8. **WPF buttons.** Open Tools > Silkscreen Preparation and
   `app_invoke_element name="Cancel"`: the dialog closes and the reply
   says `dialog_closed: true`. `app_press_dialog_button` on the same
   button answers `method: "uia"`.
9. **route_plan joins what it reports routed.** Place a route_plan
   result verbatim: Altium's DRC shows no Un-Routed Net or Net Antennae
   for the nets reported `routed`, and each `validation.violations`
   record names its layer and the two objects that are too close.

Verified on AD 26.10.1.6 with the previous script, build 2 of 2026.10.02
(scratch board), through the script side: step 1 (a bare `IsDesignator` filter refused with the
`=true` hint; an `OnLayer(...) Or ...` filter on `obj_delete` refused with
all four tracks intact), step 2 for a free text (Height 31.5 and
StrokeWidth 3.94 written and read back under both names; `Height=abc`
reported failed, text unchanged), step 3 (a point 3800 mil from a track's
midpoint deleted it at distance 0, with its bbox), step 4 (a reshape to
8000 x 5400 read back the same bounding_rect, the render covered it, and
app_ping answered after the outline refresh), step 5 (one acute corner of
24 degrees reported once, a 90 degree corner not). The silkscreen placer
read both clearances from the board's rules (10 mil each). Still to run:
steps 2 and 6 on parts, and steps 7 to 9, which need the MCP server
restarted on this tree.

---

## 23. Vias keep an annular ring, and take a template from another via

`pcb_normalize_vias` read a template-based Routing Via rule's size fields
and set nearly every via on a board to a pad no larger than its hole.
`obj_modify` could not repair them. On a scratch board only:

1. **Template rule refused.** Give the board a Routing Via rule in
   template mode, then `pcb_normalize_vias dry_run=true`: every via counts
   under `refused_template_rule`, `changed` is 0 and `note` points at
   `pcb_apply_via_template`. Without `dry_run` nothing changes either.
2. **Explicit sizes.** `pcb_normalize_vias size_mils=23.622
   hole_mils=11.811 from_size_mils=<one group>`: only that group changes,
   `before` and `after` count it, and `obj_query eViaObject
   properties="Size,HoleSize"` reads 23.622 and 11.811.
   `size_mils=12 hole_mils=12` is refused before anything is sent.
3. **obj_modify on a via.** `set="Size=30|HoleSize=15"` on a 20/12 via
   writes both; `set="HoleSize=40"` on it is reported failed and the via
   is unchanged. `set="TopXSize=50"` on a via is reported unknown, not
   success.
4. **Template copy (highest risk).** Set one via's template in the
   Properties panel, then `pcb_apply_via_template source_x=<x>
   source_y=<y> dry_run=true`, then without `dry_run`. Every other free
   via reads the source's size and hole, and the Properties panel shows
   the same template on a sample of them. `TemplateLink` is used by one
   reference script and nowhere in this codebase; an undeclared one
   would stop the polling loop, so `app_ping` after the call.
5. **Routing Via sizes.** On a rule not in template mode,
   `pcb_set_rule_properties name=<rule> preferred_via_size_mils=24
   preferred_via_hole_mils=12` answers `via_sizes_written: true` and the
   rule editor shows the values. A preferred hole at or above the
   preferred size is refused with nothing written.

Verified on AD 26.10.1.6 with the previous script, build 2 of 2026.10.02
(scratch board): step 3
(`Size=30|HoleSize=15` grew a 20/12 via and read back; `HoleSize=40` on it
reported failed, via unchanged; `TopXSize` on a via reported unknown), and
step 2's rule path (`pcb_normalize_vias` set two vias to the min/max rule's
50/28 with `before` and `after` counts, app_ping answered after). Still to
run: step 1 (needs a rule in template mode), step 2 with explicit sizes,
steps 4 and 5, which need the MCP server restarted on this tree.

---

## 24. lib_search says what it searched

`lib_search` reads open .SchLib files only, and an empty result used to
read as "no such part" even with a database library installed. Python
only: no script change.

1. With a DbLib (or an IntLib) installed, `lib_search query=<anything
   absent>` answers `count: 0`, lists the open .SchLib files under
   `libraries_searched`, and lists the DbLib under `not_searched` with
   `library_type: "database"` and a `coverage_note`.
2. With `library_path` set, `libraries_searched` is that one path and the
   reply carries no `not_searched`.

---

## 25. Database libraries: read, search, one record, place

A DbLib is a .DbLib file naming a database and its tables; each row is a
part. Four new bridge commands in Library.pas read it: `get_dblib_info`,
`query_dblib`, `get_dblib_record` and `place_dblib_component`, behind
`lib_dblib_info`, `lib_dblib_search`, `lib_dblib_get_record` and
`sch_place_dblib_component`. `lib_search` now searches every installed
DbLib too. The table definitions come from Altium's own database library
document (step 86); the rows are read over ADO, which nothing in this
codebase has used before.

**This is the highest-risk step in the release.** Every ADO member below is
new here and comes from one reference script
(`reference/altium-delphiscripts-brett/common/libADOQuery (clean).pas`):
`TADOConnection`, `TADOQuery`, `ConnectionString`, `LoginPrompt`,
`Connected`, `Connection`, `SQL.Add`, `Open`, `First`, `Eof`, `Next`,
`Close`, `FieldCount`, `Fields[I].DisplayName`, `Fields[I].AsString` and
`Parameters.ParamByName(...).Value`. Placement adds
`LoadComponentFromDatabaseLibrary` (declared in the schematic API, used by
`reference/altium-delphiscripts-brett/Sch/CompPlaceFromLib.pas`) and reads
back `DatabaseTableName`. An undeclared one stops the polling loop with a
dialog no `Try/Except` catches, so run `app_ping` after every item, and
stop at the first item that does not answer.

You need an installed DbLib whose database this machine can open (an
Access .mdb or .accdb is the simplest), one key value from it, and a
scratch schematic sheet. Item 6 writes to that sheet: `app_checkpoint`
first.

1. **Altium only, no ADO.** `lib_dblib_info library_path=<dblib>
   with_fields=false`. Expect every table the DbLib editor shows, with its
   `enabled` flag; `connection.kind` and `provider` right for the database;
   `has_password` true only if the connection has one, and
   `connection.redacted` showing `***` where it was; `connected: null`.
   Each table's `key_field` is the column the DbLib editor marks as the
   lookup key, with `key_field_source: "key_setting"`. `app_ping`.
2. **ADO connection (highest risk).** The same call without `with_fields`.
   Expect `connected: true` and each enabled table's `fields` listing the
   columns the DbLib editor's field mappings show, `key_field_found: true`,
   and `symbol_ref_field` / `footprint_fields` matching its [Library Ref] /
   [Footprint Ref] mappings. Repeat with the DbLib open in the Libraries
   panel: Access is then held Share Deny Write by Altium, and the Mode=Read
   connection must still open. `app_ping`. If the loop stops here on
   `TADOConnection`, this Altium does not expose ADO to DelphiScript:
   record the version and skip to item 7.
3. **Search.** `lib_dblib_search query=<part of a known part number>`:
   hits carry `table`, `key`, `symbol_ref`, `footprints` and
   `matched_field`, and `rows_scanned` is above 0. A query that matches
   nothing gives `count: 0` with every enabled table under
   `tables_searched`. `fields=["<a real column>","Nonsense"]` searches the
   one and lists `Nonsense` under `unknown_fields`. `query="10%'"` answers
   without error and matches only that literal text. `app_ping`.
4. **One record.** `lib_dblib_get_record library_path=<dblib>
   table=<table> key=<a key from item 3>`: `found: true`,
   `lookup: "parameter"`, and `fields` holds every column with the values
   the database shows. A key that is not there gives `found: false`, not
   an error. `app_ping`. A `lookup` of `"scan"` means the parameterised
   query failed on this provider: the answer is still right; record the
   provider.
5. **lib_search.** `lib_search query=<the same text>`: the DbLib rows
   are in `results` with `source: "dblib"`, the DbLib is in
   `libraries_searched` and not in `not_searched`, and `dblib_searches`
   reports it searched. With `include_dblibs=false` the reply is step
   24's: the DbLib under `not_searched`, its reason naming the switch.
6. **Placement (highest risk, edits the sheet).** On the scratch sheet,
   `sch_place_dblib_component library_path=<dblib> table=<table> key=<key>
   x=1000 y=1000 rotation=90 designator=U99`: `placed: true`,
   `database_linked: true`, its library reference the symbol from item 4. The part
   is on the sheet at (1000, 1000), turned 90 degrees, with the record's
   parameters, and Update From Libraries sees it as a DbLib part. Nothing
   is left on the cursor. `app_ping`. If the call times out, look for an
   Altium dialog with `app_list_open_dialogs` before anything else.
   Uninstall the DbLib and repeat: `NOT_AVAILABLE`, sheet unchanged. A
   table the DbLib does not declare: `TABLE_UNKNOWN`, sheet unchanged.
7. **Credentials.** With a DbLib that has a password (a SQL Server login
   or a password-protected .accdb), no reply carries it:
   `connection.redacted` reads `Password=***`. Point a copy of that DbLib
   at a server that does not exist: `CONNECT_FAILED`, and neither the
   error nor anything in `libraries` quotes the connection string.
8. **A part's link through obj_query.** `obj_query eSchComponent
   properties="DatabaseTableName,DatabaseLibraryName,DesignItemId"` on the
   sheet from item 6 reads the table, the DbLib's file name and the key.
   On a part from a .SchLib the first two read empty; on any other object
   type they are listed under `properties.unreadable`.

Verified on AD 26.10.1.6 (scratch folder, Access .accdb through ACE OLE DB
12.0, a two-table sample DbLib with a .SchLib and .PcbLib made by this
server's own library tools): items 1 to 6, with `app_ping` answering after
each. ADO works from DelphiScript: the connection opened read-only and
listed every column; a search containing SQL matched nothing and did no
harm; the record was found with `lookup: "parameter"`; lib_search found
a part by its manufacturer part number in the DbLib; and the placed part
carried its database link, key and every mapped column (Value visible,
the rest hidden), at the location and rotation asked. Two findings from
the run: Altium's own DbLib layout keeps the connection in
`[DatabaseLinks]`, keys each table by its `UserWhereText`, and puts every
field mapping in a `[FieldMapN]` section (a first sample with the
connection in a `[DataSource]` section was parsed by this reader but
Altium found no connection and placed nothing); and Altium's component
count for a DbLib is not its row count (0, then 1, for five rows), so
`lib_get_installed_libraries` reports it as unknown. Item 7 is not run.
Item 8 is new in the following build.

---

## 26. Fixes from a second full board run

Results that looked right and were not, from a board taken end to end on
a Spanish Altium. On scratch documents only. New identifiers, all from
Altium's API reference or two independent reference scripts:
`SystemOptions.PolygonRepour` and `eAlwaysRepour` (documented),
`SetState_CopperPourInvalid` (PolygonReFitBO.pas), `PourIndex` and
`Poured` (PolygonBenchmark.pas and PCBObjectInspector.pas), and
`IPCB_Region.Area` (documented). Any of them undeclared stops the loop at
the first repour or polygon read, so run item 2 before relying on the rest.

1. **Exact vias.** `pcb_place_via x=1000 y=1000 size_mm=1.2
   hole_size_mm=0.6`, then `obj_query eViaObject properties="Size,HoleSize"`:
   47.244 and 23.622 mil (1.2 and 0.6 mm), not 47 and 24. `size=20
   hole_size=20` is refused with `BAD_SIZE` and places nothing.
2. **Repour.** A scratch board with a solid pour that runs past the board
   edge and a Board Outline Clearance rule. `pcb_get_polygons`: note
   `copper_area_mm2` and `copper_pieces`. Raise the rule's clearance,
   `pcb_repour_polygons`: `repoured` true, `rebuilt` 1, the item's
   `copper_area_mm2_after` below `_before`, no yes/no prompt, and
   `pcb_get_polygons` reads the new area while `area_mm2` (the outline)
   is unchanged. Shelve the polygon and repour: `shelved` 1, `repoured`
   false, nothing poured. `app_ping` after each.
3. **STEP export.** With a schematic tab focused, `proj_export_step
   output_path=<scratch>\board.step`: the board is focused, and either
   `generated` true with the file there, or `generated` false with
   `dispatched` true and nothing claimed. Record which; false means
   `PCB:ExportSTEP3D` does not take `FileName` on this build.
4. **ECO direction.** A scratch project whose schematic has one changed
   footprint. With the SCHEMATIC focused, `proj_sync_pcb`: the board is
   focused and the ECO dialog lists the PcbDoc, not the SchDoc, as the
   affected document. Press Close without executing, and confirm the
   schematic is unchanged.
5. **Replicated part.** On a sheet with a dual op-amp `U1` part A,
   `sch_replicate_component designator=U1 part_id=2`: `shared` true. Move
   both parts with the mouse: no "An item with the same key has already
   been added". Save, close and reopen the sheet: both parts are there,
   once each.
6. **Pads near a round edge.** A round scratch board with a pad turned
   329.5 degrees 0.5 mm inside the edge. `audit_find_pads_near_board_edge
   clearance_mils=118` lists it at about 19.7 mil, and `unmeasured` is 0.
7. **Outline render.** `pcb_render_svg` on the same board draws a full
   circle, with no straight edge across any quadrant.
8. **Footprint target.** In a scratch PcbLib with footprints A and B, B
   open in the editor: `lib_add_footprint_tracks footprint_name=A` puts
   the tracks in A (`lib_probe_footprint` on both), and a name that does
   not exist is refused with nothing written.
9. **3D body origin.** `lib_link_3d_model component_name=A` with no
   offset: `moved_to_footprint_origin` true, and after a save and reload
   the body sits on A's origin, not 50000 mil away.
10. **Footprint copy.** `lib_copy_footprint source_name=A new_name=A2`
    in the same library with A open in the editor: `primitives_realigned`
    above 0, and after a save and reload A2's pads read the same
    coordinates as A's (`lib_get_pad_geometry`).
11. **Copper less its holes.** On item 2's board, put the pour on a net
    (`pcb_modify_polygon net=GND`) with an unnetted via inside it and
    repour: `copper_area_mm2_after` drops by the cleared ring and
    `copper_area_exact` is true. Reads `Region.MainContour`,
    `Region.HoleCount`, `Region.Holes` and a contour's `X`/`Y`
    (Hyperlynx_Exporter.pas), new here.
12. **Pad name and shape.** `pcb_place_pad shape=rectangular name=P1`
    places a rectangular pad, and `obj_query ePadObject
    properties="Name"` reads `P1` (it read empty). `shape=square` is
    refused with `BAD_SHAPE` and places nothing.

Verified on AD 26.10.1.6 with the script of 2026-10-05, build 2, on a scratch board and
library kept out of every project: item 1 (47.2441 and 23.622 mil read
back; 20/20 refused, nothing placed); item 2 (no prompt, `app_ping`
answered, and after the pour was put on GND the repour cleared the
unnetted via, seen on screen); item 3 (`generated` false with `dispatched`
true, no dialog and no file, so `PCB:ExportSTEP3D` takes no file name on
this build); item 6 on a rectangular board, since no tool draws a round
outline (a 47.2 mil via 500 mil in at 476.38 mil, and an obround
12 x 45 mil pad turned 329.5 degrees at 9.78 mil, which is its end cap);
item 8 (FP_A got its tracks with FP_B current; an unknown name refused);
item 9 (the footprint origin read 50000,50000 mil and the body sat on it);
item 10 (A2's pads at plus and minus 1.27 mm like A's, from a fresh read
but not after a save and reload). Not run: items 4 and 5 need a person at
the editor, item 7 a round outline. Found on the way, and items 11 and 12
in the following build: `copper_area_mm2` stayed at the outline's area
because `IPCB_Region.Area` is the outer contour only; a pad's `Name`
read empty through `obj_query`; and `pcb_place_pad` turned
`shape=rectangular` into a round pad. Also open: a same-library copy
of a footprint with 4 primitives counted 6.

Items 11 and 12 verified on AD 26.10.1.6 with the script of 2026-10-06,
build 1, on the same scratch board: a GND pour over an unnetted 50 mil
via read `copper_area_mm2` 410.405 against an outline of 412.902, the
ring of a 25 mil radius plus 10 mil clearance, with `copper_area_exact`
true and the loop answering afterwards; `shape=rectangular` placed a
rectangular pad whose `Name` read `P1` and matched a `Name=P1` filter,
and `shape=square` was refused with nothing placed.

---

## 27. Lengths in millimetres, and a new document in front

Footprint and pad tools took whole mils only, so a metric land pattern
came out up to 12.7 um off its grid. `units="mm"` now carries lengths as
given. On scratch documents only.

1. **A new document is focused.** With another PcbLib in front,
   `app_create_document kind=PCBLIB` on a scratch path: `focused` true,
   and `app_get_active_document` names the new file. A path in a folder
   that does not exist is refused with `NOT_SAVED`, naming the folder.
2. **Pads in mm.** In the new library, `lib_create_footprint`, then
   `lib_add_footprint_pads units=mm` with pads at x 1.625 and -1.625,
   0.3 x 1.15: `lib_get_pad_geometry` reads 1.625 and 0.3 x 1.15 mm,
   not 1.6256 and 0.3048. A pad with no size reads 1.524 mm (60 mil).
3. **Tracks, arc and text in mm.** `lib_add_footprint_tracks units=mm`
   with a 0.12 mm width, `lib_add_footprint_arc units=mm radius=0.5` and
   `lib_add_footprint_text units=mm size=1`: each lands at the size
   given. `units=inch` is refused on every one with nothing written.
4. **Mils unchanged.** The same calls without units place what they did
   before: 60 mil pads where no size is given, whole mils exact.
5. **Board pad in mm.** On a scratch board, `pcb_place_pad units=mm
   x=12.7 y=25.4 shape=rect x_size=0.3 y_size=1.15`: `pcb_get_pad_properties`
   reads 500 and 1000 mil, 11.811 x 45.276.

Verified on AD 26.10.1.6 with the script of 2026-10-06, build 1, on a
scratch library and board kept out of every project, with a client sheet
in front at the start: item 1 (`focused` true and the new library active;
a missing folder refused, named); item 2 (pads at -1.62500056 and
1.62500056 mm, 0.2999994 x 1.15000024 mm, each within one internal unit;
the unsized pad 1.524 mm); item 3 (track, arc and text created in mm and
`inch` refused with nothing written; their sizes have no readback tool,
and they go through the same conversion as the pads); item 4 (plus and
minus 1.27 mm, 0.762 x 1.016 mm, default 1.524 mm, as before); item 5
(63.5 and 50.8 mm read 2500 and 2000 mil, 0.3 x 1.15 mm read 11.811 x
45.2756 mil, rectangular). The first attempt at item 2 came back rounded
to whole mils because the MCP server was still running the previous
Python; a server restart is part of loading this change.

## 28. A simulation runs, and a dialog press presses what it names

`sim_run` sent `Sim:RunMixedSim`, which AD 26 does not run: nothing
opened, nothing was written, and the tool reported success. It now runs
the project's simulator output, the way the schematic's Simulate menu
does, and succeeds only when a results document appears. Separately,
`app_press_dialog_button` asked for "Don't Save" on the WPF "Unsaved
Changes" prompt pressed Save. Item 3 is Python, so it needs the MCP
server restarted. On scratch documents only.

1. **A simulation runs and reads back.** Copy one sheet of Altium's
   "Simulation Quick Start" example into a scratch folder, then
   `proj_create`, `proj_add_document`, `proj_load_sheets`, activate the
   sheet and call `sim_run`: `ran` true, `results_document` names
   `Simulation\<project>.sdf`, `results_saved` true with the file on
   disk and no Save As dialog, `results` holds an Operating Point with
   v(in) about 2.52 V, and the focused document is the sheet again.
2. **No run, no success.** With a scratch PcbLib focused and no
   schematic project, `sim_run` returns `SIM_NOT_RUN` and nothing opens.
3. **Settings reach the next run.** With the item 1 project still open,
   `sim_setup_analysis transient={"stop":"2u","step":"10n"}
   outputs=["v(out)"]`: `reloaded` true and no "Reload?" prompt. Then
   `sim_run` and `sim_get_results analysis="Transient Analysis"`: the
   time wave ends at 2 us. Change it to 3u and repeat without closing
   the project: it ends at 3 us. This is the step where `DoFileLoad`,
   `SupportsReload` and `UpdateModifiedDate` first run; if the loop stops
   at it, one of them is not available to scripts.
4. **Don't Save presses Don't Save.** Close a scratch project whose
   settings file Altium changed in memory, so that "Unsaved Changes"
   lists it. Answer with `app_press_dialog_button button_caption="Don't
   Save" dialog_title="Unsaved Changes"`: `method` is `uia`, the dialog
   closes, no Save As dialog follows, and nothing is written.

Measured by hand on AD 26.10.1.6 before the change, through
`obj_run_process`: `Sim:RunMixedSim` left the scratch folder unchanged;
`WorkspaceManager:GenerateReport` with `ObjectKind=Simulator|Index=1|Action=Run`
opened `Simulation\SimOne.sdf` with an operating point (V(in) 2.524 V); an
`.nsx` netlist opened as a document and run with `ADVSIM:RunSimulator`
produced a transient and an operating point; and the old press sent Enter,
which opened "Save [project_sim_config.simcfg] As...", cancelled by hand.
Also measured: a hand-written `.simcfg` added to a project is read at
open (its transient stop time and AC and DC values were used), but a run
from a script did an operating point, DC sweep, transient and AC every
time whatever its on/off flags said; and an edit made while the project
was open was not used, raised "has been modified ... Reload?", and was
later overwritten by Altium's own copy. The handlers themselves have not
run yet.

## 29. Footprints from a package drawing

`lib_create_footprint_from_package` builds a whole footprint from a
datasheet package description: IPC-7351B lands, paste windows, silkscreen
with a pin 1 dot, assembly outline and `.Designator`, courtyard and
height, then reads the pads back and fails on any difference. It needs
two new handlers (`add_footprint_regions`, `get_mech_layers`) and four
optional fields on `add_footprint_pads`, so the script must be the new
build and the MCP server restarted. On a scratch PcbLib only, kept out of
every project. The package specs below are the datasheet cases the engine
is tested on; print one as JSON with
`python -c "import json; from tests.design._landpattern_cases import soic8; print(json.dumps(soic8().to_dict()))"`
(and `qfn16` for item 3).

1. **Layers by role, or a refusal.** `app_create_document kind=PCBLIB` on
   a scratch path, then `lib_create_footprint_from_package` with the
   SOIC-8 spec and no layer arguments. Either `layers` names the
   assembly and courtyard layers with the rule that chose them (a kind,
   or a name), or the call refuses, lists the library's mechanical
   layers, and `lib_get_footprints` shows nothing was created. If it
   refused, run `lib_set_mech_layers` with Mechanical13 named "Top
   Assembly", kind "Assembly Top", and Mechanical15 named "Top
   Courtyard", kind "Courtyard Top", and repeat: `layers.assembly.rule`
   now names the kind.
2. **SOIC-8 (TI D0008A).** The repeat of item 1: `ok` true,
   `readback.ok` true with 8 pads read. `lib_get_pad_geometry` reads pad
   1 at -2.45, 1.905 mm, every pad 1.95 x 0.6 mm, `roundrectangle` with
   `corner_pct` 50, within one internal unit, and no manual paste or mask
   expansion. In the editor: silkscreen on Top Overlay clear of every pad
   with a filled dot by pad 1, the body outline with its pin 1 chamfer
   and a `.Designator` on the assembly layer, a rectangle on the
   courtyard layer enclosing everything, and the footprint height 1.75 mm.
3. **QFN-16 with an exposed pad (TI RGT0016C).** `ok` true, 17 pads read
   back. Pad 17 reads `paste_expansion_source` manual and a negative
   value equal to its larger side. With only Top Paste visible: four
   windows inside pad 17 and no opening the size of the pad. Every other
   pad keeps its own rule-driven paste. This is the first region placed
   in a footprint; if the windows are missing after a save and reload,
   the registration did not take.
4. **Slot, non-plated hole and a mask expansion.** A custom spec with a
   slotted pad and a non-plated hole, and `drafting={"mask_expansion":
   0.05}`:
   `{"family": "custom", "name": "SLOT_TEST", "body_x": 6, "body_y": 4,
   "custom_pads": [{"number": "1", "x": -1.5, "y": 0, "width": 2.4,
   "height": 1.4, "shape": "oval", "hole": 0.8, "hole_length": 1.6},
   {"number": "MH", "x": 1.5, "y": 0, "width": 1.0, "height": 1.0,
   "shape": "circle", "hole": 1.0, "plated": false}]}`.
   `lib_get_pad_geometry`: pad 1 `hole_type` slot, `hole_mm` 0.8,
   `hole_w_mm` 1.6; pad MH `plated` false; both `mask_expansion_source`
   manual at 0.05 mm. This is where `HoleType`, `HoleWidth`, `Plated` and
   the solder mask cache fields first run; if the loop stops here, one of
   them is not available to scripts, and the reply's `property_failures`
   names a write Altium refused without stopping.
5. **The mils rounding fix.** `lib_create_standard_footprint name=R_FIX
   family=chip pin_count=2 pitch=59.055 pad_w=31.496 pad_h=39.37
   body_w=78.74 body_h=49.213`. Select a silkscreen track: its ends sit
   at x = 39.37 mil either side, not 39. There is no track readback tool,
   so this one is read in the Properties panel.
6. **Refusals that write nothing.** Repeat item 2: refused, "already in
   the library". `lib_add_footprint_regions` with a region that has no
   layer: refused before sending. With `layer=Mechanical13` and a
   triangle: `added` 1.

Not run yet: none of these handlers or writes has executed in Altium. The
EasyEDA and KiCad twins are not part of this step; the KiCad one writes a
file that its own reply parses back, and the EasyEDA one needs a live
editor to check whether its footprint canvas is Y up.

## 30. Footprint validation

`lib_audit_footprint_vs_package` audits a footprint that already exists
against its package description: pad count, numbering, pin 1 and mirror
images, pitch, span, land sizes, land over terminal, paste, mask, origin,
and from the footprint's other primitives the courtyard, silkscreen,
assembly outline and height. It needs one new handler,
`get_footprint_primitives` in Library.pas, which READS only: the
footprint's tracks, arcs, regions (bounding box and area), fills and texts
with their layers, in mm, and its height. Every property it reads is
already read in shipped code: Track `X1`, `Y1`, `X2`, `Y2`, `Width` and
Arc `XCenter`, `YCenter`, `Radius`, `StartAngle`, `EndAngle`, `LineWidth`
(GetPCBProperty, PCBGeneric.pas), `Region.Area` (RegionCopperSqMils,
PCB.pas), `BoundingRectangle` on a region (Audit.pas) and on a primitive
(PCB.pas), the text reads of Lib_GetLibraryGeometry with `Rotation`
(Lib_ProbeDesignator), and the footprint's `X`, `Y` and `Height`. Reading
does not make it risk-free: an identifier this build rejects still stops
the loop, so run `app_ping` after item 1. The script must be the new build
and the MCP server restarted. `datasheet_fetch`, `footprint_check_package`
and `footprint_render_package` are Python only. On the scratch PcbLib of
step 29 only, with its SOIC-8 and QFN-16 footprints in it.

1. **The read.** `lib_audit_footprint_vs_package footprint_name="SOIC-8
   (D)"` with the same SOIC-8 spec as step 29: `ok` true, no findings,
   `not_examined` empty, and `primitives_read` counting the silkscreen,
   assembly and courtyard tracks and the pin 1 arc, with `height_mm`
   1.75. `app_ping` answers. If the loop stops here, one of the reads
   above is not available on this build: record which footprint was open.
2. **Paste windows and their area.** The same call on QFN-16 with the
   `qfn16` spec: `ok` true, and `notes` says 4 paste windows cover about
   65.8 % of pad 17. A coverage near 0 or near 100 times too large means
   `Region.Area` is not in internal units squared on this build.
3. **Defects are seen.** `lib_copy_footprint` the SOIC-8 to SOIC-8-BAD in
   the same library. On the copy, delete the courtyard tracks with
   `lib_delete_footprint_primitives`, and draw one Top Overlay track from
   (-3, 1.905) to (-1.5, 1.905) mm, 0.2 mm wide, with
   `lib_add_footprint_tracks units=mm`. The audit of SOIC-8-BAD reports a
   `courtyard` error (no courtyard) and a `silk` error on pad 1, and
   nothing else. The original still audits clean.
4. **Height and origin.** `lib_set_footprint_height` the copy to 0: a
   `height` warning, "no height". Move every primitive of the copy 0.5 mm
   right in the editor: an `origin` warning of 0.5 mm, `ok` still true.
5. **A turned footprint.** Rotate a third copy a quarter turn in the
   editor (select all, then rotate): `ok` true and
   `alignment.rotation_deg` 90 for a counter-clockwise turn, 270 for a
   clockwise one.
6. **Python only.** `footprint_check_package` on the SOIC-8 spec: `ok`
   true and `cross_check.ok` true. With the spec's `pitch` set to 4.9: a
   `row_fits_body` error naming the pitch and body_y. `footprint_render_package`
   writes an SVG (and a PNG where Edge or Chrome is installed) showing the
   lands with dashed green terminals over them. `datasheet_fetch
   url=https://www.ti.com/lit/ds/symlink/lm358b.pdf part_number=LM358B`:
   `ok` true, `cache` miss, a `path` under the workspace's `datasheets`
   folder that opens as the datasheet, and `pages` close to its page
   count; the same call again answers `cache` hit at once.

Not run yet: the handler has not executed in Altium. The EasyEDA twin,
`easyeda_audit_footprint_vs_package`, reads pads only and is not part of
this step; it needs the same Y-direction check as step 29's EasyEDA tool.

---

## 31. Issue fixes, phase 1 (#41, #39)

Pascal changes, none of which uses an identifier shipped code does not
already use. Nineteen error paths no longer call `PostProcess` before an
`Exit` whose `Finally` calls it again (fourteen in PCB.pas,
`Lib_SetDesignator` three times, `Gen_SetSheetSize` twice), and
`Proj_Annotate` with `order="none"` no longer closes each sheet twice.
`Gen_SelectObjects` resets the property notes, selects, then reads the
selection back with a second query pass; `GetSchProperty` answers
`Selection` for that (the read `Gen_ClearHighlights` already makes).
`obj_create` and `obj_copy` refuse with `SchOnlyTypeMessage`, which lists
schematic types only. `MatchesSplitPCB` compares a length as a number
(`FilterValueMatchesPCB`: `IsLengthProperty`, `IsFloatStr`,
`StrToFloatDef`, `Abs`). `App_Ping` lists the open `Altium_API.PrjScr`
paths (`GetWorkspace`, `DM_Projects`, `DM_ProjectFullPath`, as
`Proj_GetOpenProjects` does). The script must be the new build and the
MCP server restarted. Scratch documents only.

1. **Ping.** `app_ping`: `script_projects_open` lists the script project
   Altium has open, `bundled_script_path` names the Main.pas compared,
   and on a normal install `script_location_match` is true and
   `warnings` is empty. If `script_projects_open` is empty while the
   script project is open, this build does not list script projects in
   `DM_Projects`: record it; nothing else depends on the field.
2. **Error paths close once.** On a scratch board,
   `pcb_create_design_rule name="t" rule_type="bogus"` answers
   INVALID_PARAM; then save the board. It must save without "A command
   is currently active". On a scratch sheet, `sch_set_sheet_size
   style="Q9"` answers INVALID_STYLE; `sch_set_sheet_size
   orientation="landscape"` alone works; save the sheet. On a scratch
   project, `proj_annotate order="none"` resets designators and the
   sheets save. The create-failed paths need a factory returning Nil
   and cannot be triggered on demand.
3. **Select reports what it selected.** On the scratch board,
   `obj_modify object_type=eTrackObject filter="Layer=TopLayer"
   set="NoSuchProp=1"` (reports `properties.unknown`), then
   `obj_select object_type=eTrackObject filter="Layer=TopLayer"`: the
   reply is `matched` N, `selected` N, `success` true, with no
   `properties`, and the tracks show selected. On the scratch sheet,
   `obj_select object_type=eNetLabel`: `selected` equals `matched`.
   `obj_deselect_all` afterwards. If the loop stops on the sheet select,
   reading `Selection` is not available on that object type: record it.
4. **obj_create refusal.** `obj_create object_type=eComponentBodyObject
   properties=""`: INVALID_TYPE, saying obj_create works on schematic
   objects only and naming `pcb_place_3d_body`, with no PCB type in the
   list that follows.
5. **Decimal filters.** On the scratch board, place a track whose end
   sits on a fraction of a mil, read its `X2` with `obj_query`, then
   query with `filter="X2=<that value>"`, the same with a trailing zero,
   and the same with a comma for the point: one track each time, and no
   script dialog. Repeat on a machine set to a comma decimal separator if
   one is at hand. If a dialog appears, record its exact text: the filter
   is not written into script text anywhere, so it comes from elsewhere.

Python only, same session: `pcb_create_design_rule name="t"
scope="IsPad AND HoleSize > 3"` answers BAD_SCOPE with `suggested_scope`
"IsPad AND (HoleSize > 3)" and creates nothing; with the suggested scope
the rule is created and the Rules editor does not call it incorrectly
defined (delete it after). `app_list_panels` with Properties open answers
without a KeyError. `app_open_panel name="Properties"` with it open
answers `opened` false and clicks nothing; with a panel open that
`app_list_panels` does not list, the panel is still open afterwards and
the reply carries `toggled_back`. `app_click_menu` on a Tools path ten
times: any first read that came back empty or wrong shows `retried`. A
second MCP session started on the same workspace shows up in the first
session's `app_ping` and `app_get_status` as `other_servers`, and nothing
is stopped.

Recorded on AD 26.10.1.6 with the previous script build, scratch documents:
items 1 to 5 as written. The bogus rule type was refused and the board and
sheet then saved; `orientation="landscape"` alone needed the tool to pass
`orientation`, which it now does (it had required a style and never sent
one). The select replies read 3 of 3 tracks and 2 of 2 net labels, and
`X2=250.5`, `250.50` and `250,5` each found the one track with no dialog.
The scope refusal and its suggested scope behaved as written, the rule
was created and deleted again; `app_ping` listed other servers. Not run:
`proj_annotate order="none"`, the Rules editor's own verdict, the panel
and menu checks, and a comma-separator machine.

---

## 32. DRC freshness, managed placement, footprint stamp

The script must be the new build and the MCP server restarted.
Scratch documents only.

1. **DRC confirmed by a fresh report.** `PCB_RunDRC` reads the age of
   the board's `.DRC` report before and after the run. On a scratch
   board that already has a `.DRC` beside it, run
   `pcb_run_drc allow_modal=true` and CANCEL the dialog:
   `drc_confirmed` false, with the reason naming a cancelled check.
   Run it again and answer the dialog: `drc_confirmed` true and the
   report's modified time is now. If the second run reads false, check
   that Create Report File is ticked in the checker before suspecting
   the code.
   Then `pcb_run_drc` with no arguments: no dialog appears
   (`app_list_open_dialogs` reads none), `mode` "batch", `drc_confirmed`
   true, `report_path` in the bridge workspace, the focus unchanged, and
   the report's Rule Violations total equals `violation_count`. Recorded
   2026-10-23 on AD 26.11.1.5, scratch board: 3 violations
   (Un-Routed Net), report 14 KB HTML.
2. **Managed (Workspace) placement.** Needs a signed-in Workspace and
   an open sheet that already carries one managed part, since the
   Workspace name is read off open sheets. `lib_get_vault_name`:
   `found` true and the name Altium shows. `lib_get_vault_component
   design_item_id=<a real ID>`: `placeable` true and non-empty
   `vault_guid` and `item_guid`. Then `sch_place_vault_components` with
   that ID, three placements, on the scratch sheet with
   `allow_manual_layout=true`: `placed` 3, `linked` 3, and every item
   carries non-empty `vault_guid` and `item_guid`. Save, close and
   reopen the sheet: the parts still show as managed in the Properties
   panel. Four placements onto an empty sheet WITHOUT
   `allow_manual_layout` are refused before anything is sent. With
   every managed sheet closed and no `vault`, both tools answer
   VAULT_NOT_RESOLVED. Recorded on AD 26.9.1 before this rewrite, on
   an installation with no file libraries: `LoadComponent(4,
   <Workspace>, <ID>)` returned a linked component and the link
   survived a save, while `FindComponentSymbol` said no for every kind,
   which is why the dry run asks the loader.
3. **Footprint stamp on a placed part.**
   `sch_set_components_parameters stamps=[{"designator":"R1",
   "Footprint":"<another footprint in the same library>"}]` on a
   scratch sheet: `footprints_applied` 1, and the Properties panel shows
   the new footprint with the same library. Compile: no "Missing
   Component Models" for R1. A part with no footprint model lands in
   `footprints_not_applied`.

Python only: under WSL, `design_plan_from_sheet` on a Windows sheet path names the sheet by its
file, so a re-emit lands on the same sheet.

Not run yet: none of this has executed in Altium on this build.

---

## 33. Paging, read-backs, managed lookup, relaunch

The script must be the new build and the MCP server restarted. Scratch
documents only.

1. **Paged violations.** On a board with more than 200 stored
   violations, `pcb_get_clearance_violations`: `returned` 200,
   `has_more` true, `violation_count` the full number. Again with
   `offset=200`: the next page, no repeats.
2. **Truncation flags.** `proj_get_nets limit=10` on any project:
   `limit_hit` true and `count` 10. With the default limit on a small
   project: `limit_hit` false. `proj_get_bom limit=2` the same.
   `skipped_nil` 0 on a healthy project.
3. **Net-class members.** Make a class of two nets with
   `pcb_create_net_class`, then `pcb_get_net_classes`: that class lists
   both nets, `member_count` 2, `probe_errors` 0. `members=false`
   returns names only, faster. Record the time on a large board.
4. **Plane net.** On a scratch board with an internal plane,
   `pcb_set_plane_net layer=InternalPlane1 net=GND`: `applied` true,
   `route` "InternalPlaneNetName", and the Layer Stack Manager shows GND
   on that plane. If `route` reads "LayerObject.Net", note it: the
   documented property did not read back on this build.
5. **DbLib part.** `sch_place_dblib_component` with a multi-part row
   and `part_id=2`: `part_id` 2, `part_id_applied` true, and the sheet
   shows part B. `part_id=99`: placed, `part_id_applied` false.
6. **Pad designator.** `obj_modify` a pad on a scratch board with
   `Designator=7`: the pad reads 7 under both `Name` and `Designator`.
   `Name=` (empty) is refused and the pad keeps 7.
7. **Managed name lookup.** With a sheet open that carries managed
   parts, `lib_find_vault_components name=<a comment on one of them>`:
   every part with that comment is listed once per Design Item ID, with
   a lifecycle state. A name on no open sheet: `count` 0.
8. **Poll timer.** After StartMCPServer the activity log has
   `_session_start` and then `_tick_first`. No `_arm_failed`.
9. **Ctrl+Z while attached.** With the bridge running and a scratch
   sheet focused, move a part by hand and press Ctrl+Z: the move undoes
   at once. Press it twice more, then Detach: nothing further undoes on
   detach. Repeat with the status window minimised. Never measured on
   this codebase before.
10. **Relaunch.** Stop the bridge from the status window, then run
    `eda-agent relaunch --dry-run`: it prints the X2.EXE command. Run
    `eda-agent relaunch`: the status window comes back and `app_ping`
    answers. Run it again: "already answers", nothing started. The
    ProcName form `Dispatcher.pas>StartMCPServer` is the one Altium's own
    menu files use; if the script does not start, record what Altium
    showed.
11. **Several sessions.** Two sessions, A on a scratch board and B on a
    scratch library. B focuses its library; A then reads its board's
    nets without focusing anything: A's reply carries
    `session_document.restored` naming the board, and the nets are the
    board's. Click a third document by hand, then call a tool from A: the
    board comes back. `app_get_active_document` from B answers what is
    really in front; with `session=true` it brings the library back.
    Close A's board and call A again: `session_document.missing`, and the
    command runs on what is in front. Then, with both sessions sending
    reads, run `eda-agent relaunch --restart`: neither session reports a
    timeout, the trace shows `POLL_QUEUED ... restart`, and a session
    whose server started before the deploy gets `server_outdated` once.

Offline only, already covered by tests: the wheel carries the EasyEDA
extension source and `eda-agent easyeda-extension path|build` finds or
builds it; CI compiles everything on Python 3.11 and installs the built
wheel; `validate_requirement` returns board-intent questions in `notes`
without failing; SECURITY.md and the templates match the repository.

Recorded on AD 26.10.1.6 with the previous script build, scratch board: item 3
(class of two nets: both listed, `member_count` 2, `probe_errors` 0, no
difference in wait either way on a board this small), item 4 (`route` "InternalPlaneNetName",
read back), item 6 (the pad reads 7 under both names; `Name=` is not
written and the pad keeps 7, reported under `properties.failed`), item 8
(`_session_start` then `_tick_first`, no `_arm_failed`) and item 10:
`eda-agent relaunch` started the loop in a running Altium whose loop had
stopped, and with the loop answering it started nothing. It cannot start
one while Altium still counts a halted script as running ("Another script
executing now"); after a script halt only a restart of Altium clears that.
Not run: items 1, 2, 5, 7 and 9.

---

## 34. Issue fixes, phase 2 (#36, #46 to #58)

The script must be the new build, deployed with `install-scripts`, and the
script project closed and reopened. Scratch documents only.

1. **Unit stamps (#47).** `app_ping`: `unit_stamps` lists ten units with
   12-character values, `stale_units` empty. Edit a comment in a deployed
   unit, deploy again, re-run StartMCPServer without closing the project,
   and ping: that unit is named in `stale_units`. Close and reopen the
   project: empty again.
2. **Layer names (#46).** On a scratch PcbLib footprint with silkscreen and
   top copper, `lib_delete_footprint_primitives layer="Top Assembly"` (or
   any name the stack does not have) is refused with the layer list, and
   the copper is untouched. A mechanical layer the stack names works.
   `pcb_place_3d_body layer=<unknown>` is refused before anything is made.
3. **Pad read (#48, #50, #58).** `lib_get_pad_geometry` on a footprint with a
   custom pad: `copper_x_mm` is where the copper is and `x_mm` the origin.
   On a slotted pad `hole_rotation` reads, and `slot_aligned` is false for a
   slot whose hole crosses its copper. `mask_expansion_state` reads manual
   on a pad with a manual value.
4. **Pad setter (#54).** `lib_set_pad_properties` on a scratch pad: `plated`
   false leaves the shape alone; `mask_expansion` 0.1 (mm) reads back with
   state manual; `hole_rotation` 90 on a slot reads back 90. Save, reopen:
   the values held.
5. **Footprint vias (#55).** A footprint with a via: `lib_get_footprint_primitives`
   lists it with its diameter and hole.
6. **Save one document (#56).** Edit a scratch sheet while another open sheet
   sits in a read-only folder. `app_save_document` on the scratch sheet:
   `saved` true, and the read-only one is untouched with no dialog.
7. **Opacity (#57).** `obj_modify` an `eComponentBodyObject` with
   `BodyOpacity3D=0.5`: the Properties panel shows 50%, and it reads back
   0.5. `BodyOpacity3D=50` is refused.
8. **Mirror (#36).** Mirror a part whose body has diagonal lines (an op-amp
   triangle) and one with an arc bubble: the triangle points the other way
   and the bubble moves to the other tip, as mirroring by hand does.
   `primitives_skipped` is 0.

Recorded on AD 26.10.1.6 with the previous script build, scratch documents:
item 1 (ten 12-character stamps; a comment added to the deployed Utils.pas
named Utils in `stale_units` with the reload advice), item 2 (both
refusals, nothing created or removed), items 3 and 4 (a slot across tall
copper read `slot_aligned` false, and true once `hole_rotation` 90 turned
it along the copper; mask 0.1 mm read back manual; plated false left the
shape; all held after save and a restart of Altium), and item 6 in part:
`saved` true for the one document. `was_modified` read false on a board
changed only by script, and the file was written all the same. Not run:
item 5 (no tool adds a via to a footprint), item 7 (needs a STEP model),
item 8, and the read-only half of item 6.

The three left waiting on a live measurement, the pad cache's separate
top and bottom mask fields (#59, #61), the via mask write (#60) and text
that could not be selected after an X/Y move (#39.14), were measured and
fixed in step 36. Item 7 ran there too, with a real STEP model: 0.5 read
back and 50 was refused. Item 8 ran there, and found arcs were not moved
at all.

---

## 35. Footprint delete edits from another footprint (#42, #45, #39.16)

The current footprint's primitives live on the library board, which is
written back into the footprint whenever another footprint becomes
current. Measured on AD 26.10.1.6 on a scratch PcbLib:
`lib_delete_footprint_primitives` on the footprint on screen reported
`removed` 6 and all six were back after switching away and back;
`Board.RemovePCBObject` removed nothing from a library board, whether the
primitive came from a list, a board iterator, or was first removed from
the footprint. A remove while another footprint was current lasted
through switches, save and reopen, with the primitive freed, for 25
cycles each on primitives made in the session and on primitives loaded
from disk.

The delete now makes another footprint current when the target is on
screen (a temporary one in a single-footprint library, removed again),
removes and frees each match while its iterator is still open, and shows
the target again. `was_current` reports the switch.

1. **Delete on screen.** With a footprint on screen holding tracks on a
   mechanical layer, `lib_delete_footprint_primitives layer=<that
   layer> confirm=true`: `removed` N, `was_current` true, the same
   footprint is on screen afterwards. Switch to another footprint and
   back: the tracks stay gone. A second run removes 0.
2. **Single-footprint library.** The same in a library of one footprint:
   no extra footprint is left in the library, before or after a save.
3. **Off screen.** The same on a footprint that is not on screen:
   `was_current` false and the footprint on screen does not change.

Recorded on AD 26.10.1.6 with the previous script build: items 1 to 3, ten
cycles each, then save and a restart of Altium: the tracks stayed gone and
the library held only its own footprints. Board deletes (`obj_delete`,
`pcb_delete_object`) measured the same way on a scratch board, 25 cycles:
every delete held through save and reopen and sentinel tracks were
untouched; they are unchanged and do not free what they remove.


---

## 36. Library cleanups, footprint adds listed once, mask sides, and five field-report fixes

New: `lib_move_bodies_to_layer` and `lib_redraw_assembly` (#43). The rest
are fixes found by live measurement on AD 26.10.1.6:

* a footprint add left the footprint on screen listing the new primitive
  twice until the next footprint switch; every footprint writer now makes
  the same footprint current again afterwards;
* `obj_modify` X/Y on a board text, and `pcb_place_3d_body`, moved the
  object outside its modify bracket, so the spatial index kept the old
  place and the mouse could not pick it (#39.14);
* `pcb_set_via_soldermask_relief` refused; it writes through the via's pad
  cache now, since only the direct `SolderMaskExpansion` assignment faults
  (#60), and pad and via mask reads report the bottom side and the
  separate flag (#59, #61);
* a Board Outline Clearance rule's descriptor says `Gap=0mil` whatever it
  holds; the rule readers add `gap_mm` from the rule itself (#39.7);
* the EasyEDA importer read a region's SVG path as a point list and drew
  per-pad lead outlines as silkscreen (#39.22);
* `sch_mirror_component` never moved an arc, because a local `EArc` hid the
  `eArc` kind (names are case-insensitive), and skipped the designator.
  `lint.py` now flags a local that hides an enum constant.

1. **Bodies to one layer.** In a PcbLib with bodies on different
   mechanical layers, `lib_move_bodies_to_layer layer=Mechanical13`:
   `moved` counts each body not already there, and after save and
   reopen every body is on Mechanical13. `layer=TopLayer` is refused; a
   mechanical layer the library has not enabled is accepted with
   `layer_enabled` false and a `warning`.
2. **Assembly redraw.** `lib_redraw_assembly layer=Mechanical13
   confirm=true` on footprints with a 3D body: a rectangle the size of the
   body, `.Designator` centred in it. Run it twice: `cleared` is 5 per
   footprint the second time and one drawing remains. A body on that
   layer is not cleared. Without `confirm` it is refused.
3. **One footprint in the library.** The same redraw in a single-footprint
   library leaves no extra footprint behind.
4. **Adds listed once.** Add a track to the footprint on screen:
   `lib_get_footprint_primitives` lists it once, and so does Altium's own
   iterator.
5. **Picking a moved text.** `obj_modify eTextObject X=..|Y=..` on a board
   text, then click it at its new place in the editor: it selects.
6. **Via relief.** `pcb_set_via_soldermask_relief expansion_mils=3` on a
   board with vias: `vias_verified` equals `vias_matched`, Altium stays up,
   and each via's mask opening is 3 mil from the hole edge after save and
   reopen.
7. **Mask sides.** `lib_set_pad_properties mask_expansion=0.2
   mask_bottom_expansion=0.05 units=mm`: `lib_get_pad_geometry` reads
   0.2 / 0.05 with `mask_separate` true.
8. **Outline clearance gap.** A Board Outline Clearance rule set to 3 mm:
   `pcb_get_rule_properties` reads `gap_mm` 3 while the descriptor still
   says 0.
9. **Mirror an arc.** Mirror a placed part with an arc: the arc's centre
   reflects, a half arc's opening turns the other way,
   `primitives_skipped` is 0.

Recorded on AD 26.10.1.6 with the previous script build, scratch documents:
items 1 to 4 and 6 to 9. Item 1: two bodies moved and kept their layer
through save and a restart of Altium, the footprint on screen and one off
screen alike. Item 2: a 0603 body gave a 1.6 x 0.8 mm outline, three runs
left one outline and one text each, through save and restart. Item 4:
Altium's iterator read 11 entries for 11 objects after the add (12 for 11
before the fix); pads, pads in bulk, tracks, tracks in bulk, an arc, text,
a region and a 3D body added this way all survived save and restart.
Item 5 was measured with a spatial iterator rather than the mouse: the
text and a placed body were found at their new places and not at the
old. Item 6: two vias, 3 mil both sides from the hole edge, kept through
save and restart. Item 8: 3 mm and then 2.5 mm read back. Item 9: the
arc bubble moved from 210 to -210 mil about the part and back, and a
90..270 degree arc became 270..90. Item 5 by mouse is not run.

## 37. Field-report fixes #74 to #89, and one spelling per file path

New: `lib_add_footprint_via` (#79), `lib_set_via_properties` (#84),
`lib_count_layer_objects` (#81), `lib_get_library_origin` (#83),
`keep_layers` on `lib_move_bodies_to_layer` (#82), `paste_top_enabled` on
`lib_set_pad_properties` (#80), and the grid switches on `obj_set_grid`
(#78). Fixes, measured on AD 26.11.1.5:

* via tenting and the top paste flag are accepted and silently dropped
  while the matching expansion follows the rules, and kept once it is
  manual. Both writers make it manual first, at the value it holds, and
  say so (`mask_made_manual`, `note`);
* Altium keys an open document by the path text it was opened with, so
  `C:/dir\x.PcbLib` and `C:\dir\x.PcbLib` were two open documents. A focus
  by the other spelling loaded a second copy from disk, the edit went to
  the stale copy, and the next one raised "Object accessed after being
  destroyed" in ADVPCB. Every `*path` parameter now arrives with one
  spelling, and focus checks compare the same way;
* `Name` on a type without one stopped the bridge (#74); a pin's
  `Description` wrote the component field and raised (#75); the bare and
  Altium ellipse names did not resolve (#76); pin text settings were
  unreachable (#77); a SchLib component query and the pin toggle in a
  SchLib found nothing (#87, #89);
* a by-name symbol lookup that missed saved, closed and reopened the
  SchLib, every time (#88). It now answers from memory only and a miss is
  `COMPONENT_NOT_FOUND`; `lib_get_components` adds `unsaved_symbols` and
  `saved_names_not_in_open_library` when the library is open; a part
  suffix that cannot be reached puts the editor back on part 1.

1. **Path spelling.** Open a PcbLib as `C:/...\x.PcbLib`, add a pad, then
   `lib_set_pad_properties` with the backslash path: the pad is found,
   and the open document list holds the library once.
2. **Tenting.** On a fresh footprint via, `lib_set_via_properties
   tenting_top=true`: `tenting_top` reads true and `mask_made_manual`
   true. Then false reads false.
3. **Paste flag.** On a fresh SMD pad, `paste_top_enabled=false`, then
   `true`: `lib_get_pad_geometry` reads each, `paste_expansion_source`
   manual.
4. **Via lookup.** `units=mm`, a via 0.5 mm from the given point is not
   found (the window is 1 mil); hole and size written in mm read back.
5. **Wrong library.** Any of the four new library tools with another
   library's path: `WRONG_LIBRARY`, nothing changed.
6. **Pins.** In a SchLib symbol: `obj_modify ePin set=Name=A`,
   `ShowName=false` and `Description=X` read back; `sch_toggle_pin_visibility
   show_name=true` reports every pin of the symbol on screen.
7. **Names that would fault.** `Name` read and written on a net label:
   empty and `unknown`, and `app_ping` still answers.
8. **Grid.** `obj_set_grid snap_grid_on=false visible_grid_on=false`, read
   back by `obj_get_document_info`, then on again.
9. **Keep layers.** `lib_move_bodies_to_layer layer=Mechanical13
   keep_layers=Mechanical15`: the body on Mechanical15 stays, the others
   move; an unknown keep layer refuses and moves nothing.
10. **No save on a miss.** In an open SchLib, `lib_get_pin_list` on a name
    that is not there: `COMPONENT_NOT_FOUND` at once, and the file's
    modified time does not change. A symbol created earlier in the session
    (not the last one) is still found.
11. **Unsaved names.** Create a symbol and do not save: `lib_get_components`
    lists it in `unsaved_symbols`.
12. **Unreachable part.** `obj_query` with `scope=lib_component:<one-part
    symbol>@2`: not found, and the editor shows part 1.

Recorded on AD 26.11.1.5 with the three builds before this one, scratch
documents: items 1 to 9, except the pin `Description` write in item 6
(the build before this one wrote and read it back; earlier ones
reported it `unknown` without a fault). Before item 10's fix, the miss
saved the file and made the call wait, while two symbols created earlier
in the session were found at once without a save. Item 1 left one open copy; before the fix the same steps left two
and the pad was "not found". Items 2 and 3 were also read with the flag
written back the other way. Nothing here was saved and reopened.

## 38. Fab stack-ups, applied and checked

New: `pcb_check_stackup` and `pcb_apply_stackup_template`, over the
stack-ups in `design_list_stackups` (JLCPCB's 36, parsed from its
impedance page). No script change: both use `pcb.get_layer_stackup` and
`pcb.modify_layer`, which already reads every field back. Use a scratch
4-layer board and make sure it is the only board open, since both act on
the board Altium resolves as current.

1. **Dry run.** `pcb_apply_stackup_template template=JLC04161H-7628A`:
   four calls, the top gap 11.59 mil (0.218 + 0.0764 mm summed) with Dk
   4.27, and the board unchanged (`pcb_get_layer_stackup` before and after).
2. **Apply.** The same with `dry_run=false`: `changed` names all four
   layers, `not_changed` is empty, and `pcb_check_stackup` with the same
   template reports `matches: true`.
3. **A real difference.** `pcb_check_stackup template=JLC04161H-3313`:
   findings for the dielectric heights and Dk, each with the board's and
   the template's value.
4. **Wrong count.** On a 2-layer scratch board, apply refuses naming the
   Layer Stack Manager, and check reports one copper-count finding.

Not yet run live: the documents open on the test machine at the time
included unsaved boards that were not ours to risk.

## 39. Property layer, decimal mils, fonts and footprint models

Run live on AD 26.11 with the script build before step 40 on a scratch copy of a two-layer
round board project, pinging after every step. All passed.

1. **Polygon pour settings (#125).** `obj_query` on `polygon` reads Grid
   20, TrackSize 8, MinTrack 3, ArcApproximation 0.5, NeckWidthThreshold
   5, IslandAreaThreshold 2500, PolyHatchStyle 5, PourOver 1, PourIndex,
   Poured. Grid 5.5, IslandAreaThreshold 1234.5 and a new Name write and
   read back; PourOver 3 is refused and unchanged.
2. **Keepout restrictions (#131).** The five restrictions read true on the
   board-outline keep-out tracks and arcs; IsKeepoutForTrack false, then
   true, on six tracks; asked of 279 vias the read is blank and the loop
   stays up.
3. **Region arcs and net (#119, #126).** `pcb_place_region` with one
   vertex swept 180 degrees reports `arc_edges` 1 and the shape read back;
   Net=GND joins the GND net, Net=NO_SUCH_NET is refused, Net= leaves it
   on no net.
4. **Decimal corners (#124, #130).** `pcb_place_polygon_rect` at
   20000.25, 20000.5 to 20960.6299, 20500.75 reads those bounds back
   exactly.
5. **Footprint selection (#120).** `lib_select_footprint_primitives` on a
   PcbLib footprint selects one pad by name, two pads by type, and clears
   with a set that matches nothing.
6. **FontId gate.** FontId reads on net labels, power objects, parameters
   and designators; on wires, pins and components it is reported
   unreadable instead of raising. On a sheet entry FontId is refused and
   `TextFontId` reads 1, writes 12 and reads 12.
7. **Display mode and pin map.** A one-mode part refuses DisplayMode 1 and
   takes 0. FootprintPinMap reads "(1:1),(2:2)", takes "1:2;2:1" and reads
   "(1:2),(2:1)", takes the original back, and refuses "1-2".
8. **Footprint by name.** A placement naming a model the symbol lacks is
   placed on the library's model and listed in `footprint_issues` with the
   model it carries; naming that model in lower case counts in
   `footprints_chosen`; the Footprint key on the placed part is applied
   through the choice, not a rename.
9. **One path spelling.** WorkspaceManager:OpenObject with a forward-slash
   FileName for an open SchLib leaves one copy open (22 documents before
   and after).

Not run live: a part with several PCB models (the scratch library's parts
carry one each), so the clear-then-set order and the restore after a
failed choice are covered only by the source checks.

---

## 40. Editing a 3D body already in a footprint

New: `lib_set_3d_body`. `lib_link_3d_model` writes a body's standoff only
while it creates the body, so correcting one meant deleting the body and
linking the model again. This reads, and optionally changes, the standoff,
OverallHeight, BodyOpacity3D and Layer of the bodies in one footprint, in
place, inside a modify bracket.

Field report behind it, AD 26.10.1.5: a STEP model whose origin is at its
mid-height was linked with `offset_z=25.59` (0.65 mm). `applied` reported
`standoff_height` true, yet the model was seen sitting with its middle on
the board.

**What the live run found, and changed.** A STEP body ignores its own
`StandoffHeight`. Written by script and saved, it read back 25.5906 mil
from Altium and from the file, and the Properties panel still showed
Standoff Height 0 mm. The panel's value is the model's `MODEL.3D.DZ` in
the saved record, which nothing had written. That explains the field
report. `IPCB_Model.SetState` was then measured on a scratch copy: writing
`(10, 20, 30, 12 mil)` and saving put `ROTX=10`, `ROTY=20`, `ROTZ=30`,
`DZ=12mil` in the record, so the signature is `SetState(RotX, RotY, RotZ :
Double; Dz : TCoord)`, and only `Body.Model := Model` after it makes it
save. `IPCB_Model.Rotation` reads the 2D rotation (0 with 10/20/30 set),
and no getter for the 3D ones is known. So on a STEP body (`ModelType` 1)
`standoff_height` now writes the model's Z offset with the rotations
Altium's export of the footprint holds (`library.footprint_export`). In the test
library most STEP models sit at a non-zero rotation (90/0/90, -90/180/0),
so writing zeros there would have tipped them over. A body whose saved
record is missing, or names another model file, or a footprint whose
saved body count differs, is listed in `skipped` and left alone. A
library path that is not a file is refused before Altium sees it: asked
to open one, Altium opens a new, empty library under that name.

1. **Read.** `lib_set_3d_body footprint_name=<fp> library_path=<lib>` on a
   footprint with one body: `changed` 0, `before` equals `after`, and
   `saved_bodies` gives the model's Z offset and rotations as saved.
2. **STEP standoff.** `standoff_height=0.5 units=mm` on a STEP body with a
   rotation: `model_z_offset_written` [1]. Save, read again:
   `saved_bodies` reads the new Z offset and the same rotations, and the
   panel's Standoff Height shows 0.5 mm.
3. **Other standoff.** On an extruded body: the body's own
   `standoff_height_mils` changes and nothing is written to a model.
4. **Opacity and layer.** `opacity=0.5 layer=Mechanical15`: the panel
   shows 50% and the body is on Mechanical15. `opacity=50` and
   `layer=TopLayer` are refused.
5. **Unsaved footprint.** On a STEP body of a footprint copied and not
   saved: `skipped` names it, `changed` 0; with `opacity` as well,
   `changed` 1 and the standoff still skipped.
6. **Missing library.** A `library_path` that is not a file: refused, and
   no document opens.
7. **Index.** `body_index=2` on a one-body footprint is refused with
   `NO_BODY`.

Run live on AD 26.11.1.5 with that change's script on a scratch copy of a working
PcbLib, pinging after every step. All passed: 1 on SOT-23-3, 8-SOIC and
C0603; 2 on 6-TSOP (Z offset 41.3386 to 19.685 mil, rotations 90/0/90
kept), and on SOT-23-3 the panel and the 3D view were checked by eye;
3 on QFN16_8TR8210 (0 to 7.874 mil); 4 on SOT-23-3, kept after save,
close and reopen; 5 on a copy of 6-TSOP; 7 on SOT-23-3. Item 6 was run
before the guard and opened an empty library; the guard is unit-tested.
Not run: a footprint with several STEP bodies, which the test library
lacks, so that the saved records list in the editor's order is assumed
and only checked by model file name and body count.

---

## 41. Dialog-free STEP export, symbol parts, model export and impedance profiles

New: `lib_set_symbol_parts`, `lib_export_3d_model`,
`pcb_get_impedance_profiles`, and a dialog-free first route in
`proj_export_step`. Each call was measured live before use. Measured and NOT used: `IPCB_Model.GetState`
runs, but its four var parameters come back unchanged, so a script cannot
read a STEP model's 3D rotations (step 40's file read stays).

1. **Symbol parts.** `lib_create_symbol name=<sym> part_count=3`, pins on
   parts 1 and 3, then `lib_set_symbol_parts part_count=5
   display_mode_count=2`: 5 parts, 2 modes, `pins_removed` 0,
   `complete` true. `part_count=2`: 2 parts, `pins_removed` 2 (part 3's).
   `display_mode_count=1`: 1 mode. An unknown symbol is refused.
2. **Model to STEP.** `lib_export_3d_model` on a footprint with one
   embedded STEP model: `written` true, a valid STEP file. It is
   Altium's Open CASCADE re-encoding (117 KB from a 268 KB original),
   not the vendor's bytes. `body_index=2` is refused with `NO_BODY`.
3. **Board STEP.** `proj_export_step` on a scratch board: `route`
   `exporter`, `dialogs_answered` empty, a valid 7 MB STEP file.
   Again with `overwrite=True`: the same, and no dialog is left open.
4. **Impedance profiles.** `pcb_get_impedance_profiles` on three boards:
   `profile_count` 0, `read_errors` 0 on each.

Run live on AD 26.11.1.5 with that change's script on scratch libraries and a
scratch board (closed without saving), pinging after every step. All
passed. Not run: item 4 on a board that HAS a profile (none of the three
did), so the per-profile and per-layer reads are unmeasured and each is
guarded; a symbol's added display mode drawn and placed; a linked rather
than embedded model.

---

## 42. Variant entries, rule answers, drill pairs and more

New: `proj_set_component_variation`, `proj_net_color`,
`proj_get_declared_design_objects`, `pcb_find_dominant_rule`,
`pcb_check_rule_scope`, `pcb_clean_net`, `pcb_get_drill_pairs`,
`pcb_set_drill_pair`, `pcb_export_component_3d`, `lib_set_symbol_aliases`,
`sch_set_sheet_options`, and new `obj_query` / `obj_modify` properties
(hole tolerances, barcode and multiline text, dimension text and arrows,
pour options, part and pin swapping). `proj_create_variant` now creates
through `DM_AddProjectVariant` first, and every designator lookup on a
board asks `GetPcbComponentByRefDes` first. Measured and NOT built:
`Board.DoUndo` runs but takes back none of a script's edits.

1. **Variants.** On a scratch project with none: `proj_create_variant`
   `route` api, 1 variant. `proj_set_component_variation` on one part:
   not_fitted, then alternate with a part name (read back, and listed by
   `proj_list_variants`), then remove (`after` none), then fitted. Then
   `proj_delete_variant`: `verified` true, 0 variants.
2. **Net colour.** Read `none`, set `#FF8000` (read back), set `none`.
3. **Rules.** `pcb_find_dominant_rule rule_name=Width` on three nets
   with their own width rules and one without: each named its own rule
   and the last the catch-all. A pad pair for Clearance: the board rule.
   `pcb_check_rule_scope` on `InNet('VBUS')`: true for VBUS, false for
   GND. An unknown pad is refused.
4. **Net clean-up.** `pcb_clean_net` on a routed net: 21 to 23 pieces
   (tracks split where others meet them).
5. **Drill pairs.** Read the one pair; set backdrill and drill guide,
   read back, restore.
6. **Properties.** Read every new property on pads, vias, pours, parts
   and texts (no dimension on the board). Pad tolerances `unset`, then
   2 and -1.5 (read back 2 and 1.5: Altium keeps the size), then
   `unset`. A part's pin swapping and a pour's mitre corners and border
   written, read back and restored; `MitreCorners=maybe` refused. A
   barcode text's show-text and multiline flags take; its sizes are
   recalculated by Altium.
7. **Part 3D.** `pcb_export_component_3d` on a capacitor: a STEP file;
   an unknown part refused.
8. **Library.** On a scratch symbol: pin swap ids written and read back
   (`SwapIdPart` is the part's, shared by every pin); aliases added and
   one removed.
9. **Sheet.** `sch_set_sheet_options` read; reference zones, the custom
   zones and margin and template graphics written, read back and
   restored. On a standard sheet size `zones_x` and `margin_width` do
   not take, and `not_applied` names them.
10. **Declared objects.** `proj_get_declared_design_objects` on a
    three-sheet project: `sheets_examined` 3, all lists empty.

Run live on AD 26.11.1.5 with that change's script on a scratch project
and library, pinging after every step. All passed as described. Not
run: a dimension, a project that declares classes or pairs, and a
barcode text made in the GUI to read its kind numbers from.

---

## 43. xSignals, shared packages, text positions, net naming, library check and project setup

New: `pcb_create_xsignals`, `pcb_get_xsignals`, `pcb_find_same_package`,
`pcb_auto_position_text`, `proj_get_net_items`, `proj_project_setup`,
`lib_check_schlib`, and the part properties `LockStrings`,
`NameAutoPosition`, `CommentAutoPosition`, `FootprintDescription`,
`DefaultPCB3DModel` and `PackageSpecificHash` (read only) on
`obj_query` / `obj_modify`.

1. **xSignals.** On a board with none: `pcb_create_xsignals` from an
   MCU pin to an LED data pin through a series resistor, with a class
   name: one xSignal, its `path` the two end pads and both resistor
   pads, its length the routed length (821 mil, 9 tracks, 5 vias), and
   `class_assigned` true. `pcb_get_xsignals` lists it.
2. **Same package.** On a 143-part board: five groups (the 0402
   capacitors, the 0805 capacitors, the LEDs, the resistors, two
   SOT-23-5 parts), none without a hash. With `designator=R1`: the
   other three resistors.
3. **Text positions.** On a shown designator, anchors top_left,
   bottom_center and bottom_right each move it, and the reply's
   positions change. On a hidden designator the anchor is recorded and
   the text stays where it is (`name_shown` false). With no anchor, a
   part already at an anchor stays there. An unknown part is listed in
   `not_found`; an unknown anchor name is refused.
4. **Part properties.** `obj_modify` `LockStrings=true`,
   `CommentAutoPosition=3`, `FootprintDescription` text: all read back.
5. **Net naming.** `proj_get_net_items named_only=true` on a
   three-sheet project: the 16 named nets of 91, each label with its
   sheet and position in mils (a label on two sheets lists both). One
   net (GND): its power ports, carrying the net name, and its pins.
6. **Library check.** `lib_check_schlib` on a scratch library: Altium
   writes `<library>.ERR` beside it, read back as "No Footprint" and
   "No Description" on its one symbol. With only `duplicate_pins`
   checked: no problems.
7. **Project setup.** Read: documents in project order, no search
   paths. Moved a sheet from 5 to 2, added a search path with
   subfolders and set ports to name nets: all read back. Saved, closed
   and reopened: all three were kept. Moved it back and restored the
   option; a document not in the project is refused.

Run live on AD 26.11.1.5 with that change's script on a scratch project,
board and library. All passed as described. Not run: an xSignal class
read back by name (the class listing shows net classes only), and a
project with ports or sheet entries.

---

## 44. Drill pairs, xSignal removal, net display, single-footprint and project libraries, pin and pad properties

New: `pcb_add_drill_pair`, `pcb_delete_xsignals`, `pcb_net_display`,
`lib_save_footprint_library`, `proj_make_schematic_library`;
`proj_project_setup` gains `hierarchy_mode` (the net identifier scope)
and `output_path`; `obj_query` / `obj_modify` gain pin `DefinedFunctions`,
`Symbol_Inner`, `Symbol_Outer`, `Symbol_InnerEdge`, `Symbol_OuterEdge`,
`Symbol_LineWidth` and `HiddenNetName`, schematic part `ShowHiddenPins`,
`ShowHiddenFields`, `PinsMoveable`, `PartIdLocked`, `DisplayFieldNames`,
`OverideColors` and `PinColor`, and board pad `JumperID`, `SwapID_Pad`
and `SwapID_Part`. `proj_get_options` now names the scope in Altium's own
order (it had called 0 "Flat" and 1 "GlobalScope"). Measured and NOT
built: splitting a library into one file per part; `SplitIntoComponents`
is an undeclared identifier to a script on both library kinds.

1. **Drill pairs.** On a board with two internal planes: Top Layer to
   Internal Plane 1 added (2 pairs, read back); the same pair the other
   way round refused as `ALREADY_EXISTS`; Mechanical 1 refused; Internal
   Plane 2 to Bottom Layer added (3 pairs).
2. **xSignals.** An unknown name deletes nothing; the one xSignal deleted
   by name in another case; one made again and deleted with `all`.
3. **Net display.** GND's connection lines hidden and loop removal off,
   both read back, then restored; an unknown net listed in `not_found`.
4. **One footprint.** `lib_save_footprint_library` wrote a 138 KB
   library holding only that footprint, with the source's two pads; an
   unknown footprint refused.
5. **Project library.** With the sheets loaded,
   `proj_make_schematic_library` wrote and saved a library of the
   project's 15 placed symbols.
6. **Project setup.** The scope set to each of 0 to 4 and read back;
   `global` read back as 3 and named Global by `proj_get_options`;
   restored to automatic. The output path set and read back, then
   restored; an unknown scope name refused.
7. **Pins.** On a library symbol's pin: inner edge, outer symbol and
   line width, a hidden net name and two functions written and read
   back, then cleared; a symbol value that is not a number refused.
   Pin functions read from 1: read from 0 the list lost its last name.
8. **Parts.** Show hidden pins, pins movable, override colours and a pin
   colour written, read back and restored.
9. **Pads.** A pad's jumper id and both swap ids written and read back,
   a negative jumper id refused, all cleared.

Run live on AD 26.11.1.5 with that change's script on a scratch project,
board and libraries. All passed as described. Not run: a pin function
list on a placed part on a sheet, and the scope's effect on a compiled
hierarchical design.

---

## 45. Board grids, part STEP export, auto-save, net kinds, project options and more properties

New: `pcb_set_grids`, `pcb_export_component_model`, `app_autosave`;
`proj_project_setup` gains `append_sheet_number_to_local_nets`,
`pin_swap_by_net_label` and `pin_swap_by_pin`; `proj_get_net_items` gains
`local_scope`, `electrical`, `erc_suppressed` and bus membership;
`obj_query` / `obj_modify` gain pour `DrawRemovedNecks`,
`DrawRemovedIslands`, `DrawDeadCopper`, `ExpandOutline` and
`AutoGenerateName`, board text `Inverted`, `UseInvertedRectangle`,
`InvertedTTTextBorder`, `TTFInvertedTextJustify`,
`TTFOffsetFromInvertedRect` and `ConvertedString` (read only), schematic
parameter `ReadOnlyState`, `ParamType`, `AllowLibrarySynchronize` and
`AllowDatabaseSynchronize`, port `AutoSize`, `OverrideDisplayString` and
`HarnessColor`, and pin `Name_PositionMode`, `Name_CustomPosition_Margin`,
`Name_CustomPosition_RotationAnchor`, `Name_CustomPosition_RotationRelative`
and the same four for `Designator_`. Measured and NOT built: a rule's
`DataSummaryString` (an undeclared identifier to a script, which stopped
the loop) and a port's `CrossRef` (not known to the script engine).

1. **Grids.** Snap 10, track 2.5, via 12.5, visible 50 and 500 and lines
   instead of dots set and read back, then restored; 0 refused. The grid
   for moving parts follows the snap grid: 25 read back as 10 and was
   listed in `not_applied`, so it is read only.
2. **Part STEP.** U1 written as a 99 KB STEP file (Altium's own STEP
   writer); an unknown designator refused.
3. **Auto-save.** Read off at 30 minutes (Altium keeps 1800000 ms); set
   on at 12 minutes and read back; 0 refused; restored.
4. **Net kinds.** 91 nets: `local_scope` false only on the three nets
   that power ports name (GND, +5V, +3V3); USB_DP, joined across sheets
   by ports, reads true. 16 nets with a No ERC marker read
   `erc_suppressed`. Electrical types Passive, Input, Output and I/O.
   The signal type answered empty on every net and is not reported.
5. **Project options.** Sheet numbers on local nets on and both pin swap
   options off, read back, then restored; the project closed unsaved.
6. **Pours.** All five switches written and read back; writing
   `AutoGenerateName` renamed the pour at once (GND_L01_P000); restored
   with its name; `maybe` refused.
7. **Board text.** Inverted with a 12.5 mil border, justification 4 and
   a 3 mil offset written and read back, then restored; a negative
   border and a write to `ConvertedString` refused.
8. **Parameters.** A sheet parameter made writable, typed 1 and kept from
   library and database updates, read back, then restored; `perhaps`
   refused.
9. **Ports.** On a port placed for the test: auto size off, a display
   override and a harness colour written and read back; a colour that is
   not a number refused; the port deleted.
10. **Pin label positions.** On a library pin: name position mode,
    margin, rotation anchor and relative rotation and the designator's
    mode and margin written and read back, then cleared; a negative
    margin refused. A port property aimed at a pin was refused as not
    belonging to it.

Run live on AD 26.11.1.5 with that change's script on a scratch project,
board and library; every document closed without saving. All passed as
described. Not run: a bus member net, and a STEP export of a part with no
3D body.

---

## 46. Editor preferences, the electrical grid, net colour and jumpers, compile state and more properties

New: `pcb_view_options`, `pcb_edit_options`, `sch_editor_options`;
`obj_set_grid` gains `hotspot_grid` and `hotspot_grid_on`;
`pcb_net_display` gains `use_net_color`, `show_jumpers` and reads
`in_differential_pair`; `proj_get_compile_freshness` gains
`needs_compile` and `violation_count`; `obj_query` / `obj_modify` gain
board part `SourceDescription`, `JumpersVisible`, `ChannelOffset` and
`GroupNum`, board pad `SwappedPadName` and `OwnerPart_ID`, schematic pin
`DefaultValue` and `FormalType`, and schematic part `LibraryPath` and
`AliasAsText`.

1. **Board view options.** All ten read; pad net names and single layer
   mode flipped, read back and restored.
2. **Board edit options.** Rotation step 45 and then 15, and locked-object
   protection off, read back and restored to 90 and on. Undo levels did
   not take (33 read back as 50, listed in `not_applied`), so they are
   reported and not offered for writing.
3. **Schematic editor options.** All 21 read; components cutting wires,
   the pin name margin, the increment step and the power ground name
   written, read back and restored. The pin margins are kept at 10000 to
   the mil (the defaults read 500000 and 800000, 50 and 80 mils), so the
   tool takes and reports mils; 6 mils read back as 6.
4. **Electrical grid.** 40 mils, switched off and on again, read back.
5. **Net colour and jumpers.** GND drawn in its net colour with jumpers
   hidden, read back and restored; USB_DP reads `in_differential_pair`.
6. **Compile state.** `needs_compile` false and 2 violations read, before
   and after a compile.
7. **Board part.** U1's source description, jumpers, channel offset and
   group written, read back and restored; `x` for the group refused.
8. **Board pads.** Swap name and owner part written on the 66 pads named 4,
   read back and cleared.
9. **Schematic pin.** Default value and formal type written, read back
   and restored.
10. **Schematic part.** Aliases and library path written on J1, read back
    and restored (`*`, any library).

Run live on AD 26.11.1.5 with that change's script on a scratch project,
board and library; every document closed without saving. All passed as
described. Not run: the jumper display on a board that has jumpers, and
an electrical grid distance other than 0.

---

## 47. Routing preferences, board options, pours at a point, pair impedance and more

New: `pcb_route_options`, `pcb_board_options`, `pcb_pours_at`;
`pcb_view_options` gains `plane_draw_mode`, `pad_types_display`,
`from_tos_display`, `layer_name_display` and `draft_track_threshold_mils`;
`pcb_edit_options` gains `drag_mode` and `component_move`;
`sch_editor_options` gains the five multi-channel expansions,
`watermark_read_only_sheets`, `always_drag`, `use_printer_fonts` and
`default_template`; `pcb_set_rule_properties` gains
`dp_impedance_driven` and `dp_min_impedance` / `dp_max_impedance` /
`dp_preferred_impedance`; `pcb_get_design_rules` reports
`from_schematic`; `obj_query` / `obj_modify` gain 3D body
`OverrideColor`, `Texture` and `TextureRotation`, and the schematic
parameter flags `NameIsReadOnly`, `ValueIsReadOnly`, `IsRule`,
`IsSystemParameter` and `IsConfigurable` (read only). Measured and NOT
built: the board's undo (a scripted move of R1 by 100 mils stayed after
undo and redo), clearing compile violations (the count stayed at 2), a
dimension's text value (0 on a 500 mil dimension), and writing automatic
split planes (did not take; it is reported only).

1. **Routing options.** All seven read; auto via, shove depth and smart
   track ends written, read back and restored.
2. **View and edit additions.** Plane drawing mode and the draft track
   threshold (7 mils) written, read back and restored; drag mode the same.
3. **Board options.** The pour naming template written, read back and
   restored.
4. **Schematic display options.** All nine read; designator expansion,
   always drag and a default template written, read back and restored.
5. **Pair impedance.** On the board's DiffPairsRouting rule:
   impedance-driven with 85, 95 and 90 ohms written and read back, then
   switched off; 0 ohms refused before Altium.
6. **Rules from the schematic.** The three "Schematic Supply Nets" rules
   read `from_schematic`, the rest do not.
7. **3D body.** On U1's body: colour override, a texture file and a 45
   degree texture rotation written and read back, then restored.
8. **Parameter flags.** Read on a sheet's parameters (system parameters
   with fixed names); a write to one refused.
9. **Pours at a point.** At R1 both GND pours (top and bottom) found; a
   point off the board found none.

Run live on AD 26.11.1.5 with that change's script on a scratch project
and board; every document closed without saving. All passed as
described. Not run: a texture image that exists on disk, and the routing
mode change during an interactive route.

---

## 48. Pour growth, plane connections, wire tidy, rule settings, pre-routes and paste openings

New: `pcb_grow_pour`, `pcb_plane_connections`, `sch_optimize_wires`;
`pcb_set_rule_properties` gains Width impedance limits and
`check_connected_copper`, Height limits, Component Clearance
`vertical_gap_mils`, `show_distances` and `collision_check_mode`, Routing
Corners setbacks, Net Antennae tolerance and the Fanout Control settings,
each refused on a rule of another kind; `obj_query` / `obj_modify` gain
`IsPreRoute` and `UserRouted` on tracks, arcs and vias and the mask modes
and paste percentage on pads and vias. Measured and NOT built: a
schematic object's compile mask (J1 read back unmasked after the write
took), and the per-plane-layer connection style a pad answers (0 for
every layer whatever the rule said).

1. **Grow pour.** Top Layer-GND moved in 20 mils on every side and out
   again to its first bounds; 0 and an unknown pour refused.
2. **Plane connections.** U1's pads on a board with two planes: the rule
   style switched to direct, none and relief read 1, 2 and 0, with the
   relief width, entries, air gap, expansion and clearance of the rule.
3. **Rule settings.** Height 10/900/400 mils, component vertical gap 12
   mils with distances shown, corner setbacks 50 and 150 mils, antenna
   tolerance 2 mils, a fanout style and via grid, and Width
   impedance-driven 45/55/50 ohms with the connected-copper check, each
   read back and restored; a height setting on a Width rule and a Width
   setting on the Height rule refused, naming the rule's kind.
4. **Wire tidy.** On a scratch sheet 45 wires became 19 (90 vertices 55);
   two wires drawn end to end became one; the sheet closed unsaved and
   reopened with 45.
5. **Pre-routes.** `IsPreRoute` set on the top-layer tracks, read back,
   cleared.
6. **Paste openings.** On pads: paste mode 2, percentage on at 80, read
   back; 150 percent refused.

Run live on AD 26.11.1.5 with that change's script on a scratch project
and board; every document closed without saving. One earlier test call to
`proj_force_recompile` saved the scratch sheet, as that tool does with
any unsaved document; the sheet held only restored values then. All
passed as described. Not run: a pour grown into a keepout, and paste
percentages on a stencil output.

---

## 49. Rigid-flex regions, layer stacks, bend lines, Gloss and Retrace

New: `pcb_get_board_regions`, `pcb_split_board`, `pcb_remove_split_line`,
`pcb_set_board_region`, `pcb_layer_stacks`, `pcb_add_bend_line`,
`pcb_modify_bend_line`, `pcb_delete_bend_line`, `pcb_gloss`.

1. **Read.** A plain board: one region on "Board Layer Stack" with its
   four copper layers. A rigid-flex fixture: nine regions (five rigid,
   four flex arms on "Research Flex" with GND and PWR), one bend line per
   arm with its points, radius 300 mils, angle -90 and fold order.
2. **Split.** A line across the plain board made two regions, both named
   alike; renamed by index ("#0", "#1"); the split removed again gave one
   region. A line off the board added no region and was taken out
   (`SPLIT_DID_NOT_DIVIDE`). On the fixture, whose regions were not made
   by split lines, a split was refused (`REGIONS_NOT_FROM_SPLIT_LINES`)
   and its nine regions stayed: before that guard a split there merged
   them into two.
3. **Layer stacks.** A flex stack created, Top and Bottom Layer enabled
   in it, one disabled again, renamed, assigned to a region and back,
   removed; an unknown stack refused.
4. **Bend lines.** On a fixture arm: radius, angle and fold order
   changed and restored, the line deleted and added again with the same
   points. On the plain board: a line across a region stretched to its
   edges; one outside it refused (`BEND_OUTSIDE_REGION`) and removed.
5. **Lock.** A region locked in 3D and read back.
6. **Gloss and Retrace.** Gloss on two nets: 8 tracks to 11 and 297 to
   293 mils, 9 tracks to 5 and 463 to 453 mils; Retrace then left the
   first net as it was.

Measured and NOT built: reading a split line's points ("Undeclared
identifier: FromPoint"); `TCoordPoint` records (their fields are
undeclared to a script, so points are `TPoint` from `Point()`); split
lines made with the full region rebuild (the line was thrown away).

Run live on AD 26.11.1.5 with that change's script on scratch copies of
the plain board and the fixture; every document closed without saving.
All passed as described. Not run: bend lines folded in the 3D view, and a
split on a board with existing split lines.

---

## 50. Layer stack manager: physical stack, dielectrics, impedance profiles, layer order, vias

New: `pcb_physical_stack`, `pcb_set_dielectric`, `pcb_impedance_profile`,
`pcb_impedance_profile_layer`, `pcb_via_structures`; `pcb_add_layer`
gains `above` / `below`. `pcb_get_impedance_profiles` now reads a
profile's layers by asking for each copper layer; it no longer reports
the reference layers, which a script cannot name.

1. **Physical stack.** A 4-layer board: 13 layers top down (paste,
   overlay, mask, copper and dielectrics) with Z, thickness, Dk,
   material and type, 64.25 mils in all; the rigid-flex fixture: 13
   layers, 23.86 mils. Altium's Z runs down from the top copper.
2. **Dielectric.** Dielectric 1 set to Df 0.021, a stiffener, Dk 4.3,
   one mil thicker and Isola 370HR, read back (the board then 65.25
   mils), restored; Top Solder Dk 3.5 to 3.8 and back; a copper layer
   refused.
3. **Stack style.** 0 to 1 and back, read back.
4. **Profiles.** A 50 ohm single and a 90 ohm differential profile
   created; Top Layer added to the first with width limits 4 to 12
   mils, solder mask modelled 0.8 mils, then width 9 mils locked;
   Bottom Layer added to the second with gap 6 (5 to 8) mils; renamed,
   retargeted and removed; a second profile of the same name refused.
   A newly added layer starts disabled with no width until Altium's
   solver runs.
5. **Layer order.** MidLayer1 added below Top Layer went in second.
6. **Vias.** 279 vias read: no protection structure and no back
   drilling on that board.

Measured and NOT built: a trace record's own layer and its reference
layers (V7 layer handles a script cannot name: "Undeclared identifier:
Name"); the layer object as the profile's layer argument ("Could not
convert variant of type (Dispatch) into type (Integer)"; the ID works).

Run live on AD 26.11.1.5 with that change's script on scratch copies;
every document closed without saving. All passed as described. Not run:
a via with a protection structure or back drilling, and a layer
inserted above another.

---

## 51. Board output and editor settings, testpoint rules, sheet zones, net colours

New: `pcb_gerber_options`, `pcb_print_options`, `pcb_paste_options`,
`sch_reference_zones`. `pcb_set_rule_properties` takes `testpoint`;
`pcb_set_grids` gains `visible_big_factor` and the grid units;
`pcb_view_options`, `pcb_edit_options` and `sch_editor_options` gain more
preferences; `pcb_net_display` gains `color` and `from_project`;
`obj_query` / `obj_modify` gain DrillType, IsVirtualPin, FlippedOnLayer
and BorderSpaceType.

1. **Gerber and print setup.** Read on a 4-layer board; embed apertures,
   film width 25000 mils, decimals 2 and plus tolerance 0.01 mils
   written, read back and restored; print scale 2, pad numbers off,
   holes on and composite type 1 the same.
2. **Testpoint rules.** Fabrication Testpoint (kind 43) and Assembly
   Testpoint (kind 57): sizes, edge clearance, grid and under-part
   settings written, read back and restored; the Clearance rule refused
   (`WRONG_RULE_KIND`).
3. **Grids.** Coarse factor 10 and snap unit mil written and restored.
   The fine factor reads 1 and stayed 1 for 2, 5, 0.5 and 10; it is
   reported only.
4. **Board preferences.** Paste keeps its net, array count 4, increment
   "2", step -150 and angle 30; transparent layers, pad net font
   Consolas, its minimum size, board area colour; confirm delete,
   netlist comment check, auto-pan speed and pour redraw threshold: each
   written, read back and restored. The repeat step reads 10000 to the
   mil (1000 mils read 10000000).
5. **Schematic preferences.** Increment without the leading zero,
   Ctrl + double-click, selection memory confirm, device sheet editing
   and watermark, cutter grid multiple, cutter length (10000 to the mil)
   and physical view dimming: written, read back and restored.
6. **Object properties.** Pad MH1 drill type 2 written and read back,
   7 refused, restored to 0; board text BorderSpaceType 1 and back;
   IsVirtualPin and FlippedOnLayer read (a bottom-side part reads false:
   it is the "flip on layer" option, not the side).
7. **Sheet zones.** 29 objects on a sheet with their zones ("3B"),
   filtered to ports and power ports.
8. **Net colours.** GND given orange and switched on: the pour drew
   orange on screen. +3V3 given a project colour, then `from_project`:
   +3V3 took it and switched on, GND and every net without one listed in
   `no_project_color`. All restored.

Measured and NOT built: hole symbols (the call showed nothing on the
board with the drill drawing layer on, and nothing reads whether they
are shown); special string resolution through the project (every name,
CurrentDate included, answered not resolved); a dimension's TextValue
(read 0 on a 1000 mil dimension). Simulation probes, profiles and
waveform data are not reachable from a script.

Run live on AD 26.11.1.5 with that change's script on scratch copies;
every document closed without saving and the files hashed the same
before and after. All passed as described.

---

## 52. Contributed fixes, the via delete, unpoured pours, bodies by identifier, the via middle size

Taken from pull requests #137 (a lone via mask value sets both sides),
#138 (object walks always filtered) and #139 (decimal mils in the
remaining handlers), and fixes for issues #141, #136, #135 and #140.
`pcb_delete_object` searches every layer when no layer is given and
reports the layer of what it deleted; `pcb_place_polygon_rect` and
`pcb_place_polygon_board` take `pour` and report `pour_skipped`, `poured`,
`repour_mode` and `name`; `lib_select_footprint_primitives` and
`lib_delete_footprint_primitives` pick 3D bodies by `identifier` prefix;
a footprint via's unreadable middle size reads null with
`mid_unreadable`. `lib_delete_footprint_primitives` no longer faults.

1. **Decimal mils (#139).** A via array from -2000.25, -2000.75 at a
   33.3 mil pitch: four vias at X -2000.25, -1966.95, -1933.65,
   -1900.35, no drift.
2. **Via delete (#141).** Each of those four deleted with no layer
   given, at distance 0, reported on Multi Layer; the via count back to
   279.
3. **Mask (#137).** A board via with a manual mask: 4 / 2 written, then
   6 alone gave 6 / 6, then 8 with a bottom of 3 kept 8 / 3. A library
   via: 0.1 / 0.05 mm separate, then 0.2 alone gave 0.2 / 0.2. On a via
   whose mask follows the rule, the same board write did not take.
4. **Walks (#138).** Library select by type (2 pads) and by layer (2
   objects) still selects.
5. **Bodies by identifier (#135).** Two bodies added with identifiers
   Envelope_Test_Body and Envelope_Test_Courtyard beside the footprint's
   STEP body; select by prefix took the two; delete by prefix removed
   the two and left the STEP body. A pad set with an identifier refused.
   Delete by object_type body and by layer also ran.
6. **Library delete.** It faulted with an access violation in the
   script engine: reading I_ObjectAddress off the footprint after its
   library iterator was gone. The footprint is now fetched by name,
   compared by name, and sent no modify messages. A crash leaves later
   footprint writes faulting in the same Altium session, so every
   result above was taken again after a clean restart.
7. **Unpoured pours (#136).** Placed with pour false: the reply says
   pour_skipped and names the polygon (Top Layer-GND 1), which
   pcb_repour_polygons then found by name. On AD 26.11 Altium poured
   the new polygon anyway, also with its repour preference at never,
   and `poured` reports that.
8. **Via middle size (#140).** A footprint via set top-middle-bottom
   1.0 / 0.7 / 0.9 mm: the middle reads 0 on AD 26.11 too, and is
   reported null with mid_unreadable.

Run live on AD 26.11.1.5 with that change's script on scratch copies;
every document closed without saving and the files hashed the same
before and after. All passed as described.

---

## 53. Simulation probes, the setup a run uses, a run for a sheet

`sch_place_probe` places the probe Altium's Place > Probes > Voltage
makes and takes `name`; `sim_get_probes` lists the probes on the
project's sheets; `sim_get_setup` reports the analyses a run would do and
their settings; `sim_run` runs a sheet's setup the way the Simulation
Dashboard does, takes `analyses` and `sheet`, and reports `run_mode` and
`ran_analyses`. The settings file reloads on AD 26.11, which reports it
cannot.

1. **Probe.** A probe placed by Altium's own command carried
   SimulationProbe=V (shown), ProbeVoltage=True (hidden), ProbeName,
   ProbeCustomName (hidden) and ProbeValueDisplay; the probe the script
   placed before had only ProbeValueDisplay and the simulator passed it
   over. Placed now on a wire of the Simulation Quick Start example's
   first sheet with name NODE_A: `sim_get_probes` lists it as a
   simulation probe of kind V, Altium resolved ProbeName to V_NetQ11_3,
   and every analysis of the next run carried v(netq11_3). The old bare
   probe is listed with `simulation` false.
2. **Setup.** `sim_get_setup` on that sheet read `affect` Document, the
   sheet's own settings, the analyses on, the DC sweep (R7, 100 to 1k,
   step 1, output v(out)), transient and AC settings, and the run history.
3. **Run for a sheet.** With only DC switched on in the file, the
   project's first simulator output (the old form) ran operating point,
   DC, transient and AC; the dashboard's form for the sheet ran DC alone.
   After the project was reopened, OP only in the file gave OP alone.
4. **Selection kept.** A later change of the switches, with the settings
   document reloaded or closed, did not change what ran: Altium keeps the
   selection it read at the first run after the project opened, and each
   run turns OP, DC, transient and AC back on in its copy. `sim_run`
   reports what ran from the results and, with `analyses`, says
   `selection_applied` false and why.
5. **Reload.** On AD 26.11 the settings document reports SupportsReload
   False; asked to load anyway, it did: OP and AC written to the file,
   reloaded, saved by Altium, read back OP and AC. Before, the refusal
   stopped `sim_setup_analysis`.

Run live on AD 26.11.1.5 with that change's script on a scratch copy of
Altium's Simulation Quick Start example; every document closed without
saving. All passed as described.

---

## 54. Variant values, renaming and copying a variant, the BOM a variant builds

`proj_set_parameter_variation` sets or clears the parameter values one part
takes in a variant; `proj_rename_variant` renames a variant;
`proj_copy_variant` starts a variant from another; `proj_get_bom` takes
`variant` and gives the BOM that variant builds;
`proj_set_component_variation` takes the alternate's library, symbol and
footprint. Variants are found by name or description and reported by
description, `proj_set_active_variant` sets the current variant directly,
and `proj_list_variants` gives each entry's unique id, an alternate's
library link and the variant's own parameters.

1. **Values.** On R1 in variant Lite, Value 4k7 and Comment 4k7 were
   written and read back, a name the part does not carry (Bogus) was
   written and named in `not_on_part`, then cleared. A not-fitted part
   (R6) was refused. Altium keeps an alternate's name as its varied
   Comment: setting Q6's alternate added Comment 2N2222, and R1's varied
   Comment reads back as its alternate part.
2. **Names.** The project file keeps only a variant's description; after a
   reopen every variant's name read `Variant`. Variants are now found by
   name or description and reported by description. Renamed (also the
   active one), copied and deleted by description; a name in use was
   refused for both rename and copy.
3. **Current variant.** `proj_set_active_variant` had failed (the process
   left the base design current); set directly it switched to the
   variant and back to `[No Variations]`, read back by unique id.
4. **Copy.** A copy of Lite held its three entries and three values
   (Comment not doubled), and removing an entry from the copy left Lite
   unchanged.
5. **Alternates.** An alternate with no library link was saved as one but
   loaded back as fitted. With `alternate_library` set to Miscellaneous
   Devices.IntLib, Q6's alternate 2N3906 came back as an alternate with its
   library, and so did its copy.
6. **BOM.** For a variant: 55 of 56 parts (R6 not fitted), R1 with comment
   4k7, Q6 as 2N3906, before and after the project was saved and reopened.

Run live on AD 26.11.1.5 with that change's script on a scratch copy of
Altium's Simulation Quick Start example, saved and reopened there. All
passed as described.

## 55. Libraries made from a design, the PCB library check, pad/via libraries, supplier links, pin timing, the library report

`pcb_make_library` makes a PCB library of a board's footprints;
`proj_make_integrated_library` makes an IntLib of a project's parts;
`lib_check_pcblib` runs the checks of Altium's Component Rule Check on a
PCB library; `pcb_get_pad_via_library`, `pcb_add_pad_via_template` and
`pcb_make_pad_via_library` read a board's pad and via templates, add one
and write them to a .PvLib, and `lib_install_library` /
`lib_uninstall_library` take a .PvLib; `lib_set_supplier_links` and
`lib_get_supplier_links` write and read a symbol's manufacturer and
supplier links; `lib_set_pin_timing` sets pin package length and delay,
and `lib_get_pin_list` reads them; `lib_library_report` writes an HTML
report of a library.

1. **PCB library from a board.** All 11 footprints of the board, saved
   under the name asked for and added to the project when asked. Altium
   leaves an empty file under its own name, which is removed. Until it is
   reopened, the new library reads its pads over a metre from their
   origin, so it is closed after saving; reopened, pads read at
   +/-0.48 mm and the check below gives the same answer as on the
   original library.
2. **Integrated library.** No dialog; `<project>.IntLib` rewritten beside
   the project (445 KB), read from its file time.
3. **PCB library check.** On the scratch library: two pads named MP, two
   named S1, and two unnamed holes on the USB-C footprint. A track joining
   the two pads of an 0402 was reported as shorted copper, a loose track
   as unconnected copper, and that track drawn twice as a duplicate
   primitive; a footprint with pads on the bottom layer only, 500 mil
   from its origin, as mirrored and offset.
4. **Pad/via library.** Templates made from pads C1.1 and U1.1 (named by
   Altium r55_60r14 and r120_60r15) were written to a new .PvLib with
   Altium's default template, read back after a reopen, installed (an
   install sent at once is not listed; repeated a second or two later it
   is) and uninstalled. `AddTemplate` with a template added nothing;
   `AddExternalTemplate` copies.
5. **Supplier links.** Two links written as "Manufacturer 1",
   "Manufacturer Part Number 1", "Supplier 1", "Supplier Part Number 1"
   and link 2, replaced by one link (6 removed, 4 written), unchanged
   after save and reopen.
6. **Pin timing.** Pin 1 at 120.5 mil and 35 ps, pin 2 at 12.25 ps, an
   unknown pin named in `not_found`; unchanged after save and reopen.
   `ISch_Pin.PinPropagationDelay` is undeclared to the script engine and
   halted the loop; the member is `PropagationDelay`.
7. **Library report.** 15 symbols and 11 footprints written to HTML, none
   unread.

Not checked: whether Altium shows the delay written as 35 ps (the value
is written as seconds and read back the same way), and whether Altium's Supplier Links panel lists the links.

Run live on AD 26.11.1.5 with that change's script on a scratch copy of
the RoundLED project, saved and reopened there. All passed as described.

---

## 56. Schematic placement fixes, port cross-references, designators sized to parts, layer stacks

New ports, power ports, text
frames and sheet entries take the sheet's font; `sch_place_port` takes a
width and fractional coordinates; a text frame's line breaks become
Altium's; `sch_place_components` matches a part placed from a library to
the sheet (`tidy`); `sch_tidy_port_references` moves port cross-references
to the port's free end; `pcb_resize_designators` sizes designators to
their parts, on a mechanical layer if asked; `pcb_make_layer_stack` makes
the board's stack match a wanted one through `copper_layers`,
`drop_stack_layer` and `tune_copper_layer`.

1. **Placement.** On a scratch sheet: a port 600 mil wide with AutoSize
   off, read back; the new objects carry the sheet's font id; a text
   frame with a typed `\n` shows two lines; the hidden-pin filter gives 4
   pins for a part whose copies read 8; deselect-all leaves nothing
   selected (the old process left 123).
2. **Placed part tidy.** A part placed from RoundLED.IntLib reads that
   library as its source, not `*`.
3. **Designators.** 146 parts planned, 5 written on Mechanical10 and 11,
   read back; a second run plans the same.
4. **Layer stack.** A 5-copper stack made as planned, unchanged after save
   and reopen, and shown so in the Layer Stack Manager.

Not checked live: `sch_tidy_port_references` moving a reference (the
scratch project had cross-references off).

Run live on AD 26.11.1.5 on scratch copies. Run again with the 28 October
script after the commands were rewritten: on StackTest.PcbDoc the
5-copper stack went to a 4-copper one (an empty layer dropped, a
dielectric trimmed, every layer renamed) and back (a signal layer added
between two planes, which kept both), each read back with no mismatch
and unchanged after save and reopen; on RoundLED 146 parts planned, 5
designators written and held, the same plan on a second run; on a new
sheet a 600 mil port held its width, a typed `\n` became a line break, a
part placed from RoundLED.IntLib read that library as its source, and 4
pins were listed for it.

---

## 57. Fixes across the tools, a pour's outline, project-wide designator renames, DbLib batches, body positions

`pcb_get_pour_outline` reads one pour's outline, arcs included;
`sch_rename_designators` renames designators across a project, swaps
included; `sch_place_dblib_rows` places many DbLib rows in one call;
`lib_set_3d_body` takes `center_x` / `center_y`. Fixes:
`lib_link_3d_model` applies its rotation; a sheet symbol sits on the box
asked for and its entries on its edge; a schematic line's ends read as
vertices; `pcb_create_xsignals` reads the class membership back;
`pcb_get_layer_display` says which layers the stack uses;
`app_close_document` counts the bridge's own edit record and says when
the project may still hold a discarded edit; `app_create_document`
refuses a missing folder; class members and pair nets read as names;
lengths and coordinates take fractions of a mil.

1. **Pour outline.** Pour 0 of the scratch board: 12 vertices, 6 arcs
   with centre and radius, closed. A wrong name and an index past the end
   are refused.
2. **Designator renames.** On the Live1023 scratch project U9 (two parts,
   each with its own UniqueId) and U7 swapped through temporary names and
   read back, then swapped back. U5, a three-part part, to U6, which
   another part keeps, was refused before any write.
3. **3D bodies.** CAPC1608X90N linked at 0 degrees reads 1.6 x 0.8 mm,
   at 90 degrees 0.8 x 1.6 mm. A body moved to (10, -5.5) mil reads
   there, and back at (0, 0).
4. **Sheet symbols.** A symbol asked for at (1000,1000)-(2000,2500) has
   that box; an entry 300 mil from the top on the left edge sits at
   (1000, 2200), one 500 mil down the right edge at (2000, 2000).
5. **Closing a document.** A schematic edited and closed with discard came
   back with its edits on reopen while the project stayed open: the reply
   says `discarded` false and `project_may_hold_edit` true.
6. **Ports.** OverrideDisplayString and HarnessColor read back at once
   but were gone after save and project reopen; AutoSize kept. `obj_modify`
   says so in a note.
7. **Errors.** An ambiguous designator's candidates arrive as parsed
   details. A new document in a missing folder raised Altium's save error
   modal; it is now refused before Altium makes the document.

Not checked live: `sch_place_dblib_rows` (no DbLib was installed),
the ECO focus check (it raises Altium's ECO dialog), declared class
members (the test directive did not join a net).

Run live on AD 26.11.1.5 on scratch copies.
Run again with the 28 October script after the commands were rewritten:
the RoundLED GND pour read 12 corners and 6 arcs, closed, with a wrong
name and a bad index refused; a line read 2 vertices, both ends and
`VertexLast`; the sheet symbol and its two entries sat where item 4
above says; a discarded close of a project sheet said
`project_may_hold_edit`; a document in a missing folder was refused by
the script; `sch_place_dblib_rows` refused a missing .DbLib and a .txt
row by row; an alias another symbol has, and one asked twice, were
refused with nothing changed; 107 nets read with their directives.

---

## 58. Stages to production, SDK reach, LTspice runs, company conventions, Altium 365

No Pascal changed.
`design_phase_gate`, `design_phase_answer` and `design_phase_standing`
hold a product to feasibility, prototype, EVT, DVT and PVT;
`eda-agent sdk-reach` counts the properties Altium's SDK declares that
the generic tools reach; `design_simulate_deck` runs a deck in ngspice or
LTspice; `footprint_read_ipc_name`, `lib_verify_ipc_names`,
`lib_check_naming`, `lib_make_name`, `lib_read_pin_table`,
`design_check_company_rules`, `design_read_rules_export` and
`design_compare_plans` cover company conventions; the `altium365_` tools
read and write Altium 365.

1. **Stages.** Every tool a check names exists here (a test fails if one
   does not). A product with feasibility answered for revision A is in
   prototype, and back in feasibility when asked about revision B.
2. **SDK reach.** 802 of 2,221 declared properties reached (36.1 %)
   across 46 object types: 464 of 1,040 on the schematic, 338 of 1,181 on
   the board.
3. **Simulators.** One RC deck in ngspice-47 and LTspice 24.0.12:
   both 4.96629 V at 5 ms and a 2.1972 ms rise (RC ln 9). A deck calling
   an unknown subcircuit fails in both with the engine's error. A deck
   including a file outside the workspace, or using .ferret, is refused
   before it runs. LTspice writes a failed run's log as UTF-16 with no
   byte-order mark.
4. **IPC names.** On the scratch RoundLED.PcbLib, 7 footprints agree with
   their IPC names and 5 are not IPC names.
5. **Company rules.** A trial rules file on the scratch RoundLED project
   read the BOM, parameters, nets and board rules: the 6 mil clearance
   rule passed a 4 mil minimum, 26 single-pin nets were flagged, the note
   came back as text.

Not checked live: Altium 365 (needs a workspace token or a Nexar app),
and the naming policy on a real company policy.

Run on AD 26.11.1.5 on scratch copies.

---

## 59. The Saving switch on the bridge dashboard

The Saving button in the dashboard's button grid, beside Detach, turns
every save the bridge makes on or off. It starts as "Saving on"; off, it reads
"Saving OFF" and turns amber. The
state is kept in `saving.json` in the workspace, so a restart of the
bridge or of Altium keeps it, and `app_ping` reports `saving_allowed`.

Off, the commands whose job is writing a file are refused with
`SAVING_OFF` (save, save all, project save, create document, add sheet,
make library, save copy as, simulation settings save, project close with
save, a Save menu item or process). A command that saves on the side runs,
writes nothing, and its reply lists `not_saved`. A library reload that
would drop unsaved edits is skipped. The Python side refuses its own writes
(project file cleanup, simulation settings, checkpoint restore) and the
interface routes to File > Save, a Save button and Ctrl+S.

Run live on AD 26.11.1.5 with the 28 October script on the scratch
Live1023 project: the button wrote `{"saving":"off"}` and turned amber;
`app_save_document`, `app_save_all`, `proj_save` and a save-first
`proj_close` were refused, `app_send_keys("ctrl+s")` and
`app_click_menu("File|Save")` were refused before sending anything;
`proj_add_document` and `proj_remove_document` ran and listed
`Live1023.PrjPcb` as not saved; a detach after a net label wrote nothing;
no file in the folder changed. After a bridge restart the button still
read off. Switched back on, `app_save_document` wrote the scratch sheet.

## 60. Further SDK reach: board pictures, net figures, grids, part parameters, library manager

New board tools: `pcb_render_png`, `pcb_save_board_text`,
`pcb_net_figures`, `pcb_clear_guides`, `pcb_local_grid`,
`pcb_plane_state`, `pcb_hole_symbols`, `pcb_component_parameters`,
`pcb_place_simple_body`, `pcb_file_info`. New project tools: `proj_step_export_options` (and an
`options` argument on `proj_export_step`), `proj_get_channels`,
`proj_component_models`, `lib_library_manager`, `proj_output_panel`,
`proj_add_generated_document`, and a `structure` argument on
`proj_get_net_items`. The lint now refuses a routine defined twice in the
script, since the later one silently takes every call.

Run live on AD 26.11.1.5 with the 29 October script on a scratch copy of
RoundLED: the PNG matched the board; the JSON (9.8 MB) and ASCII dumps
were written beside it; net figures gave routed and signal lengths and
delays for VBUS and USB_DP; polar and cartesian grids were added, found at
a point and deleted; drill symbols shown and hidden; a cylinder and a
sphere body placed; a baseline dimension read back four text locations;
the file version read 5.01; both plane layers read unpoured. On C1 a
parameter was set (read back 43), removed (gone from the list), and a
second remove answered "no parameter of that name". STEP settings read
and wrote back unchanged. Channels, part models, net structure, the
Output panel and adding a generated document answered. The library
manager located a part, extracted an IntLib, listed 218 parts of an
installed library, and said `known_to_manager: false` with a reason for a
library it does not hold. `proj_run_output` still answers through its own
handler.

Not reachable from scripts, so not offered: adding guides or snap points
(only deletion is given), net resistance and current, the DRC checker's
options, variant groups, the file feature list, and running one output
generator without an OutJob (`DM_Generate_OutputFilesTo` wrote nothing for
Gerber or NC Drill, with or without the OutJob's own settings string; use
`proj_run_outjob`).

## 61. One call for many: `items` on every tool

Nearly every tool takes `items`, a list of its own arguments. The items'
requests are gathered into one bulk request per command, which the script
runs item by item inside one edit: one board edit for the whole call, and
on a schematic or SchLib one edit per document, joined as the items reach
it. `obj_modify`, `obj_create`, `obj_delete` and `lib_rename_component`
send their list to the batch handlers that `obj_batch_modify`,
`obj_batch_create`, `obj_batch_delete` and `lib_batch_rename` used; those
names are no longer advertised and still answer through `tool_invoke`,
with a note naming the new form. The family tools (`pcb_calc`, `audit`,
`pcb_body`) take a list of `{kind, args}`.

On a scratch board and a scratch sheet:

* `pcb_place_arc` with 20 items: one request, the reply lists 20 placed
  arcs in order, and one Undo (Ctrl+Z) removes all 20. A single
  `pcb_place_arc` call still takes one Undo.
* Three items, the second on a layer that does not exist: the first is
  placed, the second refused with the layer error, the third reported
  skipped.
* `sch_place_net_label` with 10 items on one sheet: one Undo removes all
  10. Ten items spread over two sheets: one Undo on each sheet.
* `proj_replace_component` with two items: each new part keeps its old
  UniqueId (read it back with `obj_query`); the board still links both.
* `obj_modify` with items of different filters on one symbol's pins: the
  same reply shape as `obj_batch_modify` gave, and one Undo.
* `tool_invoke('obj_batch_modify', ...)` still works and its reply notes
  `obj_modify(items=[...])`.
* Call one tool singly three times within ten seconds: the third reply
  carries `_hint_bulk` naming `items`.

## 62. Labels where Altium puts them, library scope, and a crash told at once

Measured 2026-10-30 on AD 26.11.1.5 with the 30 October scripts, on scratch
documents:

* `sch_place_sheet_symbol` at (1000,1000)-(2200,1600): the name reads back
  at (1000,1700) and the file name at (1000,1600), not at the sheet origin.
  Before, six symbols on a real sheet had all twelve texts at (0,0)/(0,100).
* `sch_autoposition_labels` on symbols already placed: 'rotate' (90 and
  back) positioned the labels and left a 1600 x 400 symbol's size and its
  right-side entry as they were; 'modify' and 'move' changed nothing.
  `obj_query` / `obj_modify` read and write `SheetName.Location.X/Y`,
  `SheetFileName.Location.X/Y`, `.Autoposition` and `SheetName.Text`.
* `obj_modify eSheetSymbol set=SheetName.FontId=26|SheetFileName.FontId=27`
  (issue #229), measured 2026-11-07 on AD 25.8.1 on a scratch copy: both
  fonts read back, kept after a save and reopen; `Designator.FontId` and
  `Comment.FontId` on a part the same. `FontId=0`, `abc` and `-3` are
  refused (listed under `properties.failed`) and the font is unchanged.
* Same day, notes, text frames and shapes, written one property at a time,
  saved and reopened: a note's and a frame's `TextColor`, `WordWrap`,
  `ClipToRect`, `TextMargin` and a note's `Author` kept; a frame's
  `ShowBorder`, `LineWidth`, `IsSolid` kept; `Transparent` kept on a
  rectangle and an ellipse, `LineStyle` on a line and a rectangle. Read back
  and LOST on save, so refused: `Transparent` on a round rectangle, text
  frame or note, `LineStyle` on a text frame or note; a note's `ShowBorder`
  written false read back true. A note's `LineWidth` and `IsSolid` (already
  writable) are lost on save too. `FontId=0` / `abc` on a free text are
  refused; before, they were written as font 0 and font 1.
* Same day, net labels, power ports, ports and off-sheet connectors placed
  on a scratch copy, written, saved and reopened: `ShowNetName` (power
  port, off-sheet connector, port), `CrossSheetStyle` (connector, also
  from the placer's side), a port's `Height` (150.5 mils) and a text
  frame's `TextMargin` (12.5 mils) kept. A port's `Style` read back and
  came back 0 after reopen, AutoSize on or off; `IsCustomStyle`, listed
  on ISch_Port, stopped the loop when written, so it is not offered. A net
  label turned 90 degrees reads a different font id after reopen: the same
  font with rotation 90. `Text` asked of a round rectangle answers
  unreadable (it stopped the loop before).
* A part placed by `sch_place_components` or `sch_draw_template`, rotated:
  its designator and comment sit where Altium puts them for that rotation.
  Not yet measured live.
* `obj_modify eSheetSymbol set=Orientation=1`: refused as unknown, the
  loop keeps running (it halted the script with "Undeclared identifier:
  Orientation").
* A scratch SchLib, two symbols, one with a hidden power pin 11:
  `obj_query ePin scope=lib_component:HID_SYM` lists pin 11;
  `obj_modify ... filter=Designator=11 set=HiddenNetName=GND` reads back
  GND; `obj_modify eSchComponent scope=lib_component:HID_SYM
  set=ShowHiddenPins=true` matched 1 and the other symbols stayed false
  (it matched all 25 of a real library).
* A handler that halts the script: the call reports the crash as soon as
  the halt is confirmed, with the restart running behind it; other calls
  wait for the new loop. `relaunch --restart` prints, and traces as
  `RESTART`, how long each of its steps took. Not yet measured on a real
  halt.

Found while deploying: calling `LookupLibComponent` from Generic.pas left
the whole unit undeclared in Altium ("Undeclared identifier:
HandleGenericCommand" on every generic command) with no compile error
shown. A test refuses that call.

## 63. Rule limits, the copper read by kind and layer, pour names, the foreground guard

Measured 2026-10-31 on AD 26.11.1.5 with the 31 October scripts, on the
scratch board Tent.PcbDoc, closed without saving:

* A pour with Auto Naming on, `obj_modify ePolyObject set=Name=SCRATCH_POUR_A`:
  the pour reads the new name and `AutoGenerateName` false. Before, the
  reply said matched 1 and the old name stayed (#150).
* Mechanical17 enabled, `pcb_place_polygon_rect layer=Mechanical17`: the
  reply names `Mechanical17` (it said `Unknown`). `pcb_get_copper
  kinds=polygon layer=Mechanical17` finds that pour (#149);
  `kinds=via,polygon` lists the 2 vias then both pours; with the
  Mechanical17 pour selected, `selected=true` lists only it;
  `kinds=pad` is refused (BAD_KINDS) and `layer=Nowhere` (UNKNOWN_LAYER).
* `pcb_create_design_rule` made a Length rule (100 / 2500.5 mil), an
  Impedance rule (45 to 55 ohm) and Flight Time rules (rising 1.5 ns,
  falling 2 ns), each read back in `limits`. `pcb_set_rule_properties`
  in one call set the length maximum to 3000 mil, the impedance to 90 to
  110 ohm and the falling flight time to 0.75 ns; a flight time sent to
  the impedance rule came back in `limits_note`, unwritten. Altium's own
  descriptors read "Max=3000mil", "Maximum=750.0pS" and
  "Minimum=90.00Ohms Maximum=110.0Ohms".
* `app_click_menu` while Altium is busy with a bridge command waits for
  the window activation instead of refusing ("belongs to process
  None"); with the session locked or the remote desktop disconnected it
  refuses at once. Covered by simulated tests; the two real-window tests
  skip on this desktop, where the activation never stays pending.
* `pcb_get_vias offset=1 limit=1` on the 2-via scratch board: the second
  via, `count` 2, `returned` 1, `more` false; `net=GND` returns 0 of 0.
  Not yet checked on a board whose vias carry nets.
* A via placed with `pcb_place_vias`, then `app_save_document`:
  `was_modified` true (it said false after an edit made through the API).
  The via was deleted and the board saved again as it was.
* `app_get_active_document` with nothing focused now names the document
  in the editor's current view before the schematic server's last
  sheet. Not provoked live: the state needs no focused document.

## 64. Board tools from the November intake, and the Layer Stack Manager kept in step

Measured 2026-11-03 on AD 26.11.1.5 with the 3 November scripts, on the
scratch boards Tidy.PcbDoc and SymStack.PcbDoc:

* `obj_count` without a filter answers from the primitive counter and
  matches a board walk (3 tracks, 1 pad, 1 via; 0 on an empty board).
* `pcb_connected_copper` from a free pad found the pad, its track, the via
  and the bottom track, and left a separate track out; `select=true`
  selected exactly those four. A track on Mechanical33 is refused as not
  copper.
* `pcb_measure_clearance` between a pad on NA and a track on NB 3 mil
  away: the Clearance rule, 10 mil, `violation` true. With neither on a
  net Altium applies no rule; the reply then names the rule whose scopes
  take the pair, `net_scope_matches` false and `below_scoped_gap` true.
* `pcb_embedded_data` wrote, rewrote, read and deleted a record, Latin-1
  text exact; Undo brought a deleted record back. A JSON object given as
  text is stored as its JSON text.
* `pcb_view` set and restored the view; a view read after a zoom comes
  back exactly, and `centre_error_mils` stays within half of the view's
  8.9 mil step at a whole-board zoom.
* `pcb_layer_stack_manager` reads a new board's FR-4 layer as `dielectric`.
  `pcb_move_layer` moved Top Layer down and back up; the top edge is
  refused, and tracks stay on their layers.
* `pcb_get_board_statistics` counts a track on Mechanical33.
* `pcb_update_free_primitive_nets` answered Altium's Confirm box itself
  and the bridge stayed up; a board cutout no longer counts as free
  copper.
* `pcb_sync_stack_manager`, and the same sync run by `pcb_make_layer_stack`,
  `pcb_set_dielectric` and `pcb_modify_layer`: after a 2 to 4 layer
  rebuild the four kept copper layers were stale in the manager and came
  back in step with the board unchanged, still in step after a save and
  reopen. A symmetric stack edited in its centre stays symmetric; one
  made lopsided loses the flag and keeps its values.
* Adding and removing copper layers by script, on a symmetric and a
  non-symmetric stack, saved and reopened: the manager always had the same
  layers as the board.

Not run live here: the replicate-layout net count, region holes in
`pcb_apply_geometry_map` and the Online DRC switch, which their author
ran on AD 25.8.1.

## 65. Blankets, and vertex reads on objects without vertices

Measured 2026-11-04 on AD 26.11.1.5 with the first 4 November blanket build, on a scratch
project with two labelled wires, one inside the blanket and one outside:

* `sch_place_blanket` with `{"NetClass": "TESTCLASS"}` placed the
  blanket and its directive on the first vertex; after a compile
  `sch_get_blankets` listed it with that directive and coverage
  `["SIG_IN"]` only.
* `obj_query eBlanket` read `Vertices`, `VerticesCount`, `LineStyle`,
  `Collapsed`, `Transparent` and `Color`.
* `obj_modify eBlanket` set `Vertices` to an outline over both wires and
  `LineStyle=1`; after a recompile the coverage was
  `["SIG_IN","SIG_OUT"]` and `line_style` 1.
* `obj_delete eBlanket` removed it; the query then found none.
* `obj_query` on a rectangle asking `VerticesCount,LineStyle` returned
  both as unreadable and the bridge kept answering. The same request
  halted the script before.

Not run live here: a directive held inside a blanket drawn in Altium's
editor, which `sch_get_directives` now reports with owner `blanket`.

## 66. A write that raised is reported

Every `Try` around a property write whose `Except` was empty now either
calls `NoteWriteFailed`, which puts `writes_failed`, `writes_failed_at`
and `writes_warning` on the reply, or carries a comment saying why
nothing is lost (read back below, a flag in the reply, display only).
`tests/test_write_failures_are_reported.py` refuses a new silent one.
The coverage list of `sch_get_blankets` gives each blanket's `index`
instead of a position, which the compiled blanket does not have.

Live check after the deploy:

1. Ping: `altium_script_version` as at the top of this page, no stale
   units. Then one call per unit: `obj_count` (generic),
   `lib_get_components` on an open library (library),
   `pcb_get_board_statistics` (board), `proj_get_focused` (project).
2. On a scratch sheet, place a note, a text frame and a blanket; read
   them back and confirm no `writes_failed` on any of the replies.
3. On a scratch board, set a track width and a rule's comment; confirm
   no `writes_failed`.

## 67. A large reply no longer freezes Altium after it is sent

After writing each reply, the loop indexed the whole reply to read its
`error` for the status window. On a reply of several hundred KB that
held Altium's main thread for minutes (a 620 KB `obj_query` answered in
29 s, then the loop was silent for 539 s), and every session's calls
queued behind it. The loop now reads the error only when the envelope
says `success:false` in its first fields, takes it from what the
handler recorded when it built the error, and parses the reply only
when it is 64 KB or less. `tests/test_large_reply_is_not_parsed.py`
refuses a whole-reply parse there.

Live check after the deploy: on a scratch board with about 4000
tracks, `obj_query` every track with its geometry (over 500 KB), then
`app_ping`. The ping answers in under a second, and the status window
still shows an error row for a failed call such as `obj_query` with an
unknown object type.

## 68. Footprint copy, footprint repoint and sync report what happened

Three calls answered success and changed nothing (measured on scratch
copies, 2026-11-04):

* `lib_copy_footprint` with `source_library` written with forward
  slashes missed the open library, loaded a hidden second copy and copied
  into that (`primitives_realigned` -1, the copy gone after a save).
  Request keys ending in `library` or `_file`, and `destination`, now get
  the same backslash spelling as `*path` keys; the footprint copy, move
  and rotate open a closed library as a document instead of loading it
  out of sight; the copy is read back before success.
* `sch_set_components_parameters` with `Footprint` renamed the model and
  read the name back while the compiled part kept the old footprint. The
  renamed model is now taken off current and put back, each in its own
  modify, as Altium's release manager script does; the compiled part
  reads the new footprint. The sheet is marked through
  `MarkDocDirtyByPath`, so the save reports `was_modified` true; five
  more handlers had the same bare `SetModified`.
* `proj_sync_pcb` gave no reason when a part kept its footprint. Before
  closing the change order it ticks Only Show Errors and reads the rows
  by OCR into `change_order.failed_lines`; a `footprint_mismatch` row that
  one of them explains carries it as `eco_line`. "Comparator Results ...
  Continue and create ECO?", which blocked the sync, is answered Yes and
  listed in `change_order.passed`.

Live check after the deploy, on scratch copies only:

1. `lib_copy_footprint` within an open PcbLib, `source_library` written
   with `/`: the copy is listed by `lib_get_footprints` and its pads
   match the source. Into a PcbLib that is not open: it opens, and after
   `app_save_document` and a close the copy is still listed.
2. On a part with a footprint model, `sch_set_components_parameters`
   `Footprint` = another library footprint, save (`was_modified` true),
   `proj_get_component_info_many`: `footprint` is the new name.
3. Point that part at a footprint no library has and run
   `proj_sync_pcb`: `after_sync.footprint_mismatch` carries an `eco_line`
   with "Footprint Not Found".

## 69. Hierarchy read, repeated channels, compile masks, directive and No ERC options (live verified)

Measured 2026-11-05 on AD 26.11.1.5 with the last 4 November build, on a scratch
project of three sheets added by explicit `project_path`: Top with one
sheet symbol for Chan.SchDoc, Chan with ports DIN (input), DOUT
(output), PG (output) and FB (input), and Orphan linked from nowhere.

* `sch_place_sheet_symbol` with `repeat_first` 1 and `repeat_last` 4
  named it `Repeat(CH,1,4)`; `sch_place_sheet_entry` found it by `CH`,
  and `repeat` named the entry `Repeat(DIN)`. `proj_get_channels`
  listed CH1 to CH4 with `channel_index` 1 to 4.
* `proj_get_hierarchy` read 3 sheets, no read errors, and reported
  exactly the four planted breaks: SPARE entry without a port, FB port
  without an entry, PG input entry on an output port, Orphan.SchDoc.
  Altium gives compiled channels after the first only their Repeat()
  entries; those copies are not checked, and each parent is listed once.
* `sch_place_compile_mask` read back its box and `collapsed`.
* `sch_add_directive` with two parameters, `style` 1, `orientation` 1
  read back all four.
* `sch_place_no_erc` with `symbol` 1, `orientation` 2,
  `suppress_all` false, `active` true read back each.
* `sch_get_blankets` coverage of a blanket over the repeated symbol
  listed its nets and `sheet_symbols` CH1 to CH4.

Not run live here: a compile mask's effect on the netlist, and what
each `style` and `symbol` integer looks like.

## 70. Pad relief, the library's own board, the current footprint, auto-off, IPC batch

Pull requests #221, #222, #225, #227 (vincent-himpe), #223 (All4Motion)
and #228 (StarX-ai). Measured 2026-11-05 on AD 26.11.1.5 with this
build, on a scratch board and a scratch PcbLib:

* `pcb_pad_relief` on a free SMD pad read the rule's relief (4 spokes,
  10 / 10 mil), set 2 spokes, 8 mil width, 9 mil gap and read them back
  as `defined` manual; `style` "rule" put it back.
* `pcb_pad_relief_spokes` refused "E" on a round pad (its east end is an
  arc) with the reason, then placed "N" and "0" degrees and read both
  points back in `custom_spokes`.
* With a PcbLib in front, `lib_get_footprints` named the `current`
  footprint and `pcb_layer_view` read and wrote the library's own
  board (Mechanical16 hidden, then shown, both read back).

* `lib_ipc_batch_template` read the 38 templates Altium installs under
  ProgramData (family code in A1, columns, legend); "QFP" is found in
  the PQFP file, whose code differs from its name.
* `lib_generate_ipc_batch` on tables filled from TI package drawings:
  RGT0016C (VQFN-16, 4222419/E) gave 17 pads at 0.50 mm pitch, terminal
  pads 0.25 mm wide and a 1.68 mm thermal pad, with one STEP body
  extracted and checksummed; DBZ0003A (SOT-23, 4214838/F), a family the
  old check refused, gave 3 pads at 0.95 / 1.9 mm. Altium's reports: no
  errors, only its pad-trimming warnings. Afterwards the session's
  document stayed the library, not the generator's HTML report.

Not run live here: the status window's double-click (an interface
action). The generator's designator removal is off unless asked for,
and it writes nothing of its own into the output folder.

## 71. A rule or room name already on the board is refused

`pcb_create_design_rule` and `pcb_create_room` added a second rule of a
name the board already had, and Altium's priority order then decided
which applied. Both now refuse it (`RULE_EXISTS`), and
`tests/test_rule_names_are_unique.py` refuses a rule factory call with
no name check before it. Measured 2026-11-05 on a scratch board: a
second `DupCheck` rule and a room of that name were both refused, and
the first rule was unchanged.

## 72. Board rules and ERC levels from the policy folder

`pcb_apply_policy_rules`, `proj_apply_policy_erc` and
`design_apply_policy` bring a board's rules and a project's ERC levels
to `board_rules.json` and `erc_levels.json` / `erc_levels/<set>.json` in
EDA_AGENT_POLICY_DIR. They write through `pcb.create_design_rule`,
`pcb.set_rule_properties` and `project.set_erc_levels`; nothing is
deleted. Measured 2026-11-05 on a scratch board and project:

* Board: a dry run proposed two rules to create and one to rewrite
  (comment and a 12 to 20 mil gap). Applying created both and rewrote
  the third (`gap_written`); applying again created nothing, showed no
  difference and left no duplicate.
* ERC: a set extending another changed three levels and saved the
  project; a second look found all three the same.

## 73. The dashboard cockpit: the board in front, kept current, with its checks

The Layout tab's "follow Altium" draws the board in front in Altium and
lists the layout checks on it. `pcb.cockpit_state` (read only) gives the
document in front, a stamp of the parts, one of the free copper (walked
only when asked; otherwise the counter's count) and the selection. The
dashboard polls it about every 1.5 s, stretched to keep near a tenth of
Altium's script time; a change that holds still for one poll re-reads
only its sections, then the checks run. Its calls follow the front
(`following_front`): they neither put a document back nor adopt one.

Recorded 2026-11-05 on AD 26.11.1.5 with this build, on a scratch copy of
a 146-part, 2,095-copper board:

* First read, then the fast and the slow checks: 153 located findings.
  The counting poll is the lighter of the two; above 4,000 objects the
  copper is counted, not walked.
* A part moved 100 mil: parts and pads re-read, findings updated after
  the move, no copper re-read.
* A part and a net selected in Altium appeared in the state; clicking a
  part selected it and zoomed to it, a net was highlighted, a finding
  zoomed Altium to it; the focus stayed on the board throughout.
* Pinned to the scratch board while another session had its schematic
  in front, nothing was read.

## 74. Update From Libraries without the menu, every dialog answered

`proj_update_from_libraries` runs Tools > Update From Libraries or Update
From PCB Libraries as Altium's own process
(`WorkspaceManager:DocumentOptions`, `ObjectKind=Project|Action=
LibrarySynch` or `PCBLibrarySynch`), so no menu or pointer is used. With
Dialogs Automatic the dialogs on the way are answered and the change
order is executed, its failed lines read, and closed. A dialog passed on
the way can require text: the "Confirm" counting footprints no library
has is answered only when it says so, and its sentence is kept.

Measured 2026-11-05 on AD 26.11.1.5, on the scratch RoundLED project:

* Schematic: "Update From Library" Finish, then the change order
  executed and closed; no failed lines.
* Board: "Update From PCB Libraries - Options" Update All Footprints
  (Create ECO); "Confirm" read as "9 of the 155 footprints were not found
  in libraries. Continue?" and answered Yes; on Execute, "Component(s)
  Update Options" OK; the change order closed; no failed lines.

The tool focuses its document first (`document_path`). Another session
placing tracks between its own focus and its placement put 17 tracks on
this scratch board, which was discarded unsaved: placing tools should
name their board and refuse another (open).

## 75. Placement names its board

`pcb_place_tracks`, `pcb_place_vias`, `pcb_place_arcs` and `pcb_place_pads`
take `board_path`: the handler takes that board by its path at the moment
it places (through `StackBoard`), and refuses when it is not open. Without
it they act on the board in front as before. Another session focusing its
own document between a focus and a placement put 17 tracks on the wrong
board before this.

The first build called `ResolvePCBBoard` (Main.pas) directly from the four
handlers and the PCB unit then failed to load on every deploy ("Undeclared
identifier: HandlePCBCommand"); the same call through `StackBoard`, a
PCB.pas wrapper, loads.

Measured 2026-11-05 on AD 26.11.1.5 with this build: with a scratch sheet in
front, a track with `board_path` naming a scratch board went onto that
board; a path naming no open board was refused and placed nothing.

## 76. Altium 21: custom pad shapes and filtered label visibility

On AD 21.4 `eCustomShape` is an undeclared identifier, and a pad read that
reached it stopped the loop (issue #260). Custom pad shapes arrived in
22.8 (release notes, August 2022), so every pad reader now asks
`ShapeIsCustom` (Utils.pas), which reads the version first and answers
false before 22.8. The separate top and bottom mask (AD 15) and the mask
from the hole edge (AD 15.1) predate 21 and are not gated.

`pcb_set_text_visibility` with designators skipped a component with
`Continue` from inside a Try; on AD 21 a filtered call left Altium
unresponsive (issue #262). It now advances once at the end of the loop.

On AD 25 or 26, with a scratch board and library:

1. `lib_get_pad_geometry` and `pcb_get_pad_properties` on a part with a
   custom pad: the shape reads `custom`.
2. `pcb_set_text_visibility` with two designators: only those two change.

On AD 21, the same pad reads answer without stopping the loop, and the
filtered visibility call returns.

## 77. Checks before a part is built, switchable on the Config tab

The Config tab has a CHECKS group: one On / Off row per check (footprint
vs drawing, symbol vs pin table, symbol pins vs pads, 3D body vs drawing,
SPICE model file, fab export), all On by default. The panel stores the
rows switched off as `checks_off` in `preferences.json`; the server reads
it on every call. A refusal names its check and says how the user can go
ahead (`if_the_user_insists`, docs/CONFIG.md); a result built with a check
off carries `unchecked`.

With the scripts deployed, on scratch libraries:

1. Open the Config tab: six rows under CHECKS, each On, and the hint says
   every check runs.
2. Click Off on "Symbol pins vs pads": the row turns amber, the hint names
   it, the log says `check pins_pads off`, and `preferences.json` holds
   `"checks_off":"pins_pads"`. Restart the pump: the row is still Off.
3. With it On, `lib_link_footprint` linking a 3-pin symbol to a footprint
   with pads 1, 2 and EP is refused, naming pin 3 and pad EP. With it Off,
   the same link goes through and the reply carries `unchecked`.
4. Switch it back On and confirm the hint again says every check runs.
5. Fab export: on a scratch project whose OutJob has a Gerber container,
   `proj_run_outjob` without `fab` is refused, naming the outputs; with
   `fab="OSH Park"` and a 4 mil track on the board it is refused naming the
   track, the board it examined and OSH Park's quote; with
   `fab="JLCPCB"` it runs and the reply carries `fab_check`.
   With two boards in the project, the one `proj_outjob_outputs` shows as the
   Gerber output's `document_path` is checked; where it shows none, the run is
   refused until `board_path` names one.

## 78. Stacks, member gates, heights, connectivity and library reads

Measured live on AD 26.11.1.5 with this release's script unless marked.
Scratch copies only, closed without saving.

1. `pcb_layer_stack_manager` on a one-stack board: one call to the script,
   no `stacks`. On a rigid-flex board (`stacks_count` 2): a second call
   reads the model, `stacks` lists both with their own layers and spans,
   and `drill_pairs` are the board's own (one pair, not a copy of the
   first). `pcb_physical_stack` gives the same `stacks_count`.
2. A stack write below AD 22 (not measured here): its `stack_manager`
   sync answers `skipped` with the reason and the write stands.
3. Schematic members: on a sheet with one object of each kind,
   `obj_query` reads Style on a port, power port, cross-sheet connector
   and probe, LineWidth on wires, notes, text frames and signal
   harnesses, IOType / Alignment / Width on ports, part members on a
   component and Electrical / PinLength on pins. IOType on a wire,
   LineWidth on a pin or probe and Width on a net label answer blank,
   `not_on_this_type` says why, and `app_ping` still answers after each.
   `build.py` refuses to build when `scripts/altium/gen_sch_members.py
   --check` fails.
4. `pcb_get_components`: `height_mils` is the footprint's Height field and
   `model_height_mils` the tallest 3D body (null without one), with
   `height_mismatch`; `body_heights="all"` adds `bodies`. Generic
   `Height` and `ModelHeight` on `eComponentObject` agree with them.
5. `pcb_replicate_layout` on a channel whose parts sit on an inner layer
   of a rigid-flex board finds its internal net and copies its routing.
6. `proj_get_connectivity` / `_many` list `sheets`; `pins` and
   `connected_only` trim the pins and say `pins_left_out`. A multi-part
   component placed across sheets takes each pin's net from the sheet
   its part is on (not measured here: needs such a project).
7. `lib_extract_intlib` on an IntLib that would raise the Open
   Integrated Library prompt: no prompt, and `sch_libs` / `pcb_libs` list
   the sources extracted (in capitals, as FindFiles gives them).
8. `sch_place_text_frame` with fill, border and text colours and a
   margin reads them back in `style`; `C:\new\board` stays text with a
   real newline beside it or with `typed_breaks=False`.
9. A DbLib with `QuoteTableNames=0` sends its table names bare (FPC
   tests; not measured against a database here).
10. `get_dblib_record` (and `sch_relink_components` with `verify=true`) on
    a DbLib whose LeftQuote/RightQuote is not `[ ]`, `" "` or `` ` ` ``
    (MySQL over ODBC with `}` / `{`) sends the key column bare, or scans
    the table when the name needs quoting (FPC tests; not yet run live).
11. An unreadable pad shape in the board geometry reads `Unknown` and is
    drawn as its whole box.

## 79. Pull requests of 2026-11-13

Measured live on AD 26.11.1.5 with the previous release's script on scratch copies,
`app_ping` answering after every call, unless marked.

1. Justification: a text frame answers blank (unreadable), a net label
   reads it; both from the member table.
2. A text frame's `Corner.X` / `Corner.Y` read and write (1500 to 1700
   and read back).
3. Filters compare numbers as numbers: `Location.Y=5000.0` finds a net
   label at 5000; `Text=NL1.0` does not find `NL1`.
4. A schematic rectangle's corners read; `obj_clear_highlights` on a
   sheet answers `deselected: all`.
5. `proj_set_document_parameter` answers `saved: false` and
   `pending_save: true`.
6. `lib_split_pin_functions` with a sheet in front is refused, naming
   the library tool it is.
7. `lib_copy_component` of the only symbol of a library copies all of
   its pins (4 of 4).
8. `lib_add_footprint_vias` with `mask_expansion` reports the via
   `masked`.
9. A dimension's `TextSuffix` written through `obj_modify` reads back;
   a value Altium does not keep is refused (offline tests).
10. Not measured here: a multi-part DbLib symbol placed as part 1 (no
    DbLib), short paths sent in their long spelling (8.3 names are off on
    this disk), Replicate of a region in `pcb_replicate_layout`.

## 80. Basic 3D models on the Config tab

No new Altium identifiers: a body's `Model.ModelType` is already read by
`Lib_GetFootprintPrimitives` and `ComponentBodyKind`.

1. The Config tab shows a 3D MODELS group under Routing, with "Basic 3D
   models" at Not allowed on a fresh workspace. Choosing Allowed and back
   is kept as `basic_3d_models` in `preferences.json`, and the log says so.
2. `lib_audit_footprint_policies` and `lib_check_pcblib` on a PcbLib with
   one extruded-only footprint and one STEP footprint name only the first
   under `basic_3d_models`; each footprint in the geometry read carries
   `step_bodies`.
3. `pcb_get_components` gives `step_body_count` per part, and
   `basic_3d_models` names the footprints and designators that have only
   extruded bodies.
4. With Allowed, none of the three replies carries `basic_3d_models`.

## 81. Keep board in view fits the board outline

No new Altium identifiers: `BoardOutline.BoundingRectangle` and
`GraphicalView_ZoomOnRect` are already used by `PCB_View` and others.

1. On a board with parts parked well outside the outline, `obj_zoom` with
   action `board` answers `fitted_to` = `board_outline`, and the window
   shows the outline with a small margin, not the parked parts.
2. With Keep board in view On, a `pcb_move_components` call leaves the
   view fitted the same way.
3. With a schematic in front, Keep board in view still fits the sheet's
   objects.

## 82. A KiCad project rebuilt in Altium, and polygon outlines

No new Altium identifiers: `pcb.place_polygon_rect` takes a `points` outline
through `RegionPointsSplit`, shared with `library.add_footprint_regions`,
and `Polygon.Name`; `pcb.place_components` restyles each part's designator
and comment text (`Size`, `Width`, `Rotation`, `Layer`, `MirrorFlag`,
`UseTTFonts`) and sets its autoposition to manual; the component stamp
counts each designator once with a `TStringList`. `obj_query` reads a
symbol arc's `Radius`, `StartAngle` and `EndAngle` through `ISch_Arc`,
narrowed by `ObjectId` as `Corner` is. `NextBatchOp` reads exactly three
tildes as a value's `~` and then the separator.

Verified live with steps 1 to 4 and 6: ecc83 imported with
`libraries.same` True (6 symbols, 6 footprints), `nets.same` True and 33
pads in place.

1. `proj_import_from_kicad` on KiCad's `ecc83` demo, `dry_run` True, lists
   6 symbols and 6 footprints, every sheet with no `errors`, and touches no
   document.
2. The same with `dry_run` False and an empty output folder finishes every
   stage with `ok`: `nets.same` True (9 KiCad nets, 9 Altium, no
   differences) and `board.pads.same` True. The SchLib and PcbLib sit in
   the output folder and belong to the new project; no other library is
   opened or written.
3. In that SchLib, R's pins wire at (0, ±150) and are 50 mil long; its body
   is 80 by 200 mil, unfilled; its pin numbers and names are not drawn.
   ECC83 has three parts, each with its own drawing.
4. On the sheet, U1's three parts share one designator, and the drawing
   stage reports no `values` failure.
5. `pcb_place_polygon` with a five-point outline places a pour with five
   vertices and the given `name`; without `points` it places the rectangle
   as before.
6. The live import reports `libraries.same` True with `checked` 6 and 6.
   Copy the ecc83 demo to a scratch folder, change R's pin 1 length in its
   `.kicad_sch` from 1.27 to 2.54 and import that copy: the library stage
   builds the longer pin, the check still matches it, and `ok` stays True;
   the check's handling of a real difference is covered offline.
7. `obj_query` on `sch_arc` with scope `lib_component:ECC83@1` reads
   `Radius` 200 and `StartAngle` / `EndAngle` near 0.25 and 179.75 for the
   envelope's top; on an `eLine` the three come back unreadable without
   stopping the script.
8. `sch_set_components_parameters` with two stamps whose last field is
   `Datasheet=~` updates both parts (`failed` 0).
9. With a document named like the import's own (another
   `ecc83-pp.SchLib`) open, a live import refuses at once and names it in
   `open_with_the_same_name`.
10. On the imported ecc83 board, each designator has the height and layer
    of its KiCad reference text, a reference KiCad hides is not shown, and
    `label_layers_unknown` is 0.

## 83. A removed document stays out of the project file

No new Altium identifiers: `project.rewrite_file` saves the project with
`DoSafeChangeFileNameAndSave`, as `project.rename_document` does, and
`project.file_documents` reads the `[DocumentN]` sections of the saved
project file. No dialog is raised.

Verified live with steps 1 to 4: the file went from A, C, D, D to A, C
with no dialog open, the copy was gone, and the reopened project listed
A and C.

1. In a scratch project with sheets A, B, C and D, `proj_remove_document`
   with items B and D (default `save_project`): both `success` True,
   `in_project_file` False, `stale_sections.after` lists A and C, and
   `app_list_open_dialogs` reads none.
2. No `.eda-rewrite.PrjPcb` file is left beside the project.
3. `proj_close`, `proj_open`, `proj_list_documents`: A and C only.
4. Put any file at `<project>.eda-rewrite.PrjPcb` and remove another
   sheet: `stale_sections.reason` names `COPY_EXISTS`, the file is left
   as it was, and the project file is not deleted.
5. `proj_delete_sheet` on a middle sheet of a three-sheet project: the
   reopened project lists the other two.

## 84. Checkpoints and the board backup are written by Altium

No new Altium identifiers: `application.save_document_copy` opens a
document with `Client.OpenDocument` and saves it under another name with
`SetFileName` and `DoFileSave`, as `pcb.save_copy_as` does. No dialog is
raised.

Verified live on AD 26.11.1.5 on a scratch
project with a sheet, a board and an OutJob: the checkpoint held all three
as Altium wrote them and the project file as bytes; a second checkpoint
opened nothing; the board, edited and saved (160,768 to 963,072 bytes),
was 160,768 bytes again after the restore, the project was reopened, and
the second `pcb_save_copy_as` left a `.bak` of 160,768 bytes.

1. `app_checkpoint` on a scratch project: `not_written` is empty, and
   `app_list_documents` shows no snapshot left open.
2. `app_checkpoint` again with nothing changed: it returns at once.
3. Edit and save the board, then `app_restore_checkpoint`: `restored` 1,
   `unchanged` the rest, `reopened` True, `were_open` names the project's
   documents, no `.ckpt-old` file is left beside the board, and the edit
   is gone when the board is opened.
4. `pcb_save_copy_as` twice to the same target: the second reply's
   `backup` is `<target>.bak`, and that file opens in Altium.

## 85. Altium loads a saved project file; the bridge does not open it

New Altium identifiers: `IWorkspace.DM_LoadProjectHidden` and
`IWorkspace.DM_CloseProject`. To learn what a saved project file holds,
the bridge copies it beside itself as `<name>.eda-read.PrjPcb`, Altium
loads the copy as a hidden project, the bridge reads that project's
documents, and the copy and its `.PrjPcbStructure` are deleted. No dialog
is raised and the Projects panel does not change.

`app_save_all` no longer reads project files either. The bridge records
each open project's member file names before every command and again when
the project file's time changes (`project_members.txt` in the bridge
workspace), and a project whose members are not all in its record has its
file written.

Verified live on AD 26.11.1.5 on a scratch
project with sheets A to D: the load took under a second with the project
open; after B was removed and saved the loaded copy held A, C, D and the
reopened project listed A, C, D; after D was removed and saved the loaded
copy still held A, C, D, the project file was rewritten, the loaded copy
then held A, C and the reopened project listed A, C. No `.eda-read` file
was left in the folder. A copy loaded from another folder listed no
documents, which is why it is made beside the original.

1. `proj_remove_document` on the last sheet of a scratch project:
   `stale_sections.before` names the removed sheet, `after` does not, and
   `rewritten` is True.
2. `proj_close` then `proj_open` and `proj_list_documents`: the removed
   sheet is not listed.
3. The project folder holds no `.eda-read.PrjPcb` and no
   `.eda-read.PrjPcbStructure`.
4. `app_exit_active_command` with only saved projects open: `dirty_before`
   is 0.
5. Rename a sheet in the Projects panel, then `app_save_all`: the project
   file is written (`still_dirty` 0), and the reopened project lists the
   new name.

## 86. Altium answers for a database library; the bridge does not open the .DbLib

New Altium identifiers, all on the document that
`IntegratedLibraryManager.GetAvailableDBLibDocAtPath` gives:
`GetConnectionString`, `GetLibrarySearchPath`, `GetTableCount`,
`GetTableNameAt`, `TableEnabled`, `GetFieldCount`, `GetFieldNameAt`,
`GetParameterNameAt`, `IsParameterDatabaseKey`, `GetFilterText` and
`GetCommandString`. `lib_dblib_info`, `lib_dblib_search`,
`lib_dblib_get_record` and the DbLib placement tools take the connection,
the tables, each table's columns, the parameter each column maps to and
the key column from that document. The quote characters are read off the
filter text Altium writes for a column and a table's schema off the query
Altium writes for that table. The rows are still read over ADO (step 25).

Altium gives that document only for a library among its available ones. A
library that is not installed is installed for the read and uninstalled
after it; one that was installed already is left installed.

Verified live on AD 26.11.1.5 on a scratch
DbLib over a SQLite file through ODBC, with one mapped table and one
table the DbLib does not map: `lib_dblib_info` listed both tables, the
ten columns of the first, `key_field` on the column the DbLib looks parts
up by, and the [Library Ref], [Library Path], [Footprint Ref] and
[Footprint Path] columns; the search found a part by its description and
the record call returned its ten values. With the library uninstalled the
same calls answered the same and the installed list did not hold it
afterwards. A text file renamed to .DbLib answered with no connection and
no tables and was not left installed. Not measured: an Access source, a
schema-qualified table and a DbLib whose table names are not quoted.

1. With a DbLib installed: `lib_dblib_info library_path=<dblib>
   with_fields=false`. The tables, their `enabled` flags and each
   `key_field` match the DbLib editor. `app_ping`.
2. `lib_dblib_search` and `lib_dblib_get_record` on a known part: the
   same answers as step 25, items 3 and 4. `app_ping`.
3. `lib_uninstall_library` on it, then item 1 again: the same reply, and
   `lib_get_installed_libraries` does not list the DbLib afterwards.
4. `lib_dblib_info` on a text file renamed to .DbLib: `table_count` 0 and
   an empty `connection.provider`, and `lib_get_installed_libraries` does
   not list it afterwards. `app_ping`.

## 87. A new OutJob is the file Altium saved

No new Altium identifiers and no script change: `proj_create_outjob`
stages its copy in the bridge workspace and has Altium save it as the
project's file with `application.save_document_copy` (step 84). The
staged file is removed afterwards. When Altium does not save, the project
gets no OutJob and the reply says so. With the dashboard's Saving switch
off the tool is refused before anything is staged.

Verified live on AD 26.11.1.5 on scratch
copies. A copy of Altium's shipped Fabrication OutJob, saved by Altium,
kept every line the tool sets (each container's folder and file path,
release-managed off, the copper layer set, a relative and an absolute
output document); Altium changed only the job group's name and the
target printer. On a scratch project the tool returned `ok` true, the
OutJob was a member of the project, Altium read its containers back with
the new folder, the staging folder was empty and no scratch document was
left open. Not measured: an OutJob with a variant, and a save Altium
refuses.

1. On a scratch project with a board and a sheet: `proj_create_outjob
   project_path=<prjpcb> source_outjob=<an OutJob> outjob_name=Check`.
   `ok` true, `containers_read_by_altium` lists the source's containers
   with `output_dir` under the project, and `proj_list_documents` lists
   `Check.OutJob`. `app_ping`.
2. With no board in front, item 1 again under another name: `ok` true and
   `copper_layers_note` says the layer set is the template's own.
3. Saving switched off on the dashboard, item 1 again: `SAVING_OFF`, no
   file in the project folder. Switch it back on.

## 88. Reads that answered wrongly, a batch move as one edit, documents a session opened

New Altium identifier: `eSymbol` (in Altium's own SCH example script and
the schematic constants reference), read through `ISch_Symbol` only.

Verified live on AD 26.11.1.5 on scratch copies of
the 555 demo and of Altium's Bluetooth Sentinel example:

1. `proj_get_nets limit=0`: all 35 pins, `limit_hit` false.
2. `pcb_add_layer layer=BottomLayer`: ALREADY_IN_STACK, nothing saved.
3. `obj_query eComponentObject Designator,NameOn,CommentOn` reads both;
   `obj_modify NameOn=false` on C26, then its designator text reads
   `IsHidden` true; `obj_modify IsHidden=true` on a text is `failed`.
4. `obj_create ieee_symbol`, then `obj_query eIEEESymbol
   Symbol,ScaleFactor,Orientation`: 26, 100, 0. `obj_modify Symbol=5` is
   `failed` and `app_ping` answers.
5. `pcb.batch_move_components` with all 73 parts of the Bluetooth board:
   one edit, 2.7 s (37 ms a part with the round trip), and back in 2.2 s;
   no script error.
6. `app_set_active_document` on a board not open, then
   `app_close_opened_documents`: the dry run lists that board and none of
   the person's projects; with `dry_run=false` an unedited board closed,
   a modified one was kept, and a sheet Altium's list read as clean but
   the close found edited stayed open and listed.
7. Matched Lengths (`pcb_create_design_rule rule_type=matched_lengths
   value=25 match_mode=within_pair`): created, every setting read back.
   `proj_project_setup single_pin_nets=true`: read back true. `obj_create
   sch_arc Radius=200|StartAngle=0|EndAngle=270`: read back as written.

Not measured: the DbLib key quoting on a MySQL DbLib (no such DbLib here).

## 89. Grids with their extent, reference layers, a library's current footprint, sheet title block

No new Altium identifier outside the SDK's own interfaces:
`IPCB_CartesianGrid.SetProperty_QuadrantSizeX/Y`,
`IPCB_GridManager.CreatePlacementGridIterator` and `DeleteGrid`,
`IPCB_TraceImpedance.SetState_RefTopLayer/RefBottomLayer`, and
`ISch_Document.SetState_TitleBlockOn/BorderOn`.

Verified live on AD 26.11.1.5 on scratch copies of
the RoundLED demo:

1. `pcb_local_grid add_cartesian` with `width=900 height=600`: read back
   900 and 600 mil; with none given Altium's own 300 mil. `list` names
   both and the board grid; `delete` by name removes only that one. With
   `length_units=mm` a 1.25 mm step is 1.25 mm.
2. `pcb_impedance_profile_layer bottom_reference=BottomLayer` on a new
   profile: read back, and `pcb_get_impedance_profiles` (the Layer Stack
   Manager's model) gives Bottom Layer; `none` clears it.
3. `pcb_add_layer MidLayer1 reopen=false`: `copper_thickness_mils` 1.4
   (Altium gave it a thickness, so none was set); removed again.
4. `lib_set_current_footprint LED_WS2812B-2020`: `was` the previous one,
   and `lib_get_footprints` reads the new one current.
5. `sch_set_sheet_options title_block_on=false border_on=false`, then
   both true: each read back as set.
6. `sch_get_active_net`: a selected net label answers SWDIO by the
   `lines` route, a selected wire +3V3 by `getnet` in 16 ms.
7. A removal from the middle of a project's documents
   (`project.remove_document` then `finish_removal`): the loaded file
   listed exactly the members, and the file was rewritten.

Not reproduced: a reply naming a same-named sheet of another open
project (two copies of one project open, a sheet added to each).

## 90. A DbLib's quote from Altium's own query, parts removed from the middle, a count per part

No new Altium identifier: `IDatabaseLibDocument.GetCommandString`,
`ISch_Lib.SetState_CurrentSchComponentRemovePart` and
`ISch_Component.CurrentPartID` were already in use.

Verified live on AD 26.12.2.8 on scratch files:

1. A SQLite DbLib (MSDASQL, SQLite3 ODBC Driver) with a table named
   `Amp-Parts` and key column `Part Number`, in three copies: quotes
   `[ ]`, none set, and `" "`. `lib_dblib_info`, `lib_dblib_search` and
   `lib_dblib_get_record` answered on all three, the record by
   `parameter`. With no quote set Altium's own filter text quoted with
   `"`, so the fallback to the query's quote did not run here; a DbLib
   whose filter text carries no quote (reported on AD 25.8 over MySQL and
   PostgreSQL) is covered by the Free Pascal tests only.
2. `lib_set_symbol_parts remove_parts=[2, 4]` on a 6-part symbol whose
   parts 2 and 4 hold pins: refused `PART_HAS_PINS`, nothing changed.
3. `remove_parts=[3, 5]` (empty parts): 4 parts left, pins 5-6 on part
   3 and 7-8 on part 4 (`obj_query` per `@N`). Then `remove_parts=[2]`
   with `allow_pins`: 3 parts, pins per part 2, 2, 2.
4. `lib_set_current_component part=2`: an unscoped `obj_query ePin`
   reads part 2's pins. `part=1` reached; `part=9` `PART_NOT_REACHED`.
5. `obj_count ePin Designator=7` with `lib_component:NAME@1`, `@3`, `@2`:
   0, 1, 0 (all 0 before the fix).

## 91. A Clearance rule's table by object kind, the silk-to-mask choice, a pair's uncoupled run, a single new pin

New Altium identifiers: `IPCB_ClearanceConstraint.GetClearance` /
`SetClearance` (two primitives made for the call, never on the board) and
`IPCB_SilkToSolderMaskClearanceRule.GetState_IsClearanceToExposedCopper` /
`SetState_IsClearanceToExposedCopper`. `MaxUncoupledLength` was already
written on create.

Verified live on AD 26.12.2.8 on a scratch copy of
a board and of a library, closed without saving:

1. `pcb_get_rule_properties Clearance`: 45 cells, all 3.937 mil (the
   0.1 mm gap), and `scope_1`, `scope_2`, `comment`.
2. `object_clearances_mils={"Track-SMDPad": 4, "Text-*": 3.5}`: 10 cells
   written, Track-SMDPad 4 and every Text cell 3.5 read back, the rest
   unchanged. `{"Arc-Arc": 6}` changed Arc-Arc alone, so arcs are a kind
   of their own. On the Width rule: `WRONG_RULE_KIND`.
3. `clearance_to_exposed_copper=false` on a Silk To Solder Mask rule:
   `false` read back, and `pcb_get_rule_properties` reads `false`.
4. `dp_max_uncoupled_length_mils=250` on a Differential Pairs Routing
   rule: 250 read back.
5. `library.add_pin` at 500, -300 on a symbol: `lib_get_pin_list` reads
   the pin at 500, -300 (0, 0 before the fix).

## 92. A record of unsaved documents, documents named by path, a woken poll loop, rows, grids, the impedance solver

Each defect was run first on the code before the change, then on the
change, on AD 26.12.2.8 with scratch copies of a project and two
libraries:

1. Instructions: 4,843 characters before (Altium, minimal tools), cut at
   4,096 by the client; 4,083 after.
2. `obj_modify set="Y1_mm=..."` in a mm session: refused as unknown
   before, written after.
3. A footprint description set through the API on a PcbLib: Altium's
   `modified` read false before and after; `app_edited_documents` now
   lists the library with the command that edited it.
4. Altium's private memory over three idle minutes: +25.6 MB with the
   timer loop, -1.6 MB with the woken loop. A client that does not wake
   the loop waited about 2 s a call on the woken loop; it now brings the
   loop back to the active rate and is answered in about 140 ms.
5. `app_set_active_document` with a file name two open projects share:
   refused, saying so; with a name one open document has: brought to the
   front.
6. `pcb_set_grids` fine #FF0000 dots, coarse #00FF00 lines: read back.
7. `rows_read` board tracks on the top layer: 2,795 scanned, rows with
   ids, in 0.7 s.
8. `pcb_compute_impedance` on a 90 ohm pair profile on the top layer over
   Mid-Layer 1: the width solved to 13.84 mil (90.04 ohm); with
   `modes` solving the gap, 5.98 mil (89.96 ohm), the mode read back.
9. Footprint track, via and region added to a new footprint without the
   footprint broadcast, saved, closed and reopened: all three read back.
10. `proj_annotate` on three sub-parts of one dual inverter at `U?`: U1,
    U2 and U3 before; after, with two more sub-parts of a second device,
    U1 holds parts 3, 1 and 2 and U2 parts 1 and 2.

Not reproduced here: the zoom to an off-sheet connector found it before
the change too (reported on AD 26.1); the pad crash on a blank PcbLib
(reported on AD 26.10). Not run live: a design rule linked to an
impedance profile across a stack load (no tool links a rule to a
profile), and spokes aimed at a concave corner (no tool makes a custom
pad).

## 93. A footprint pad whose copper is an outline

New Altium identifiers: `IPCB_Pad4.LinkCustomShape`,
`HasCustomShapes` and `GetState_RegionShapeOnLayer` (read only: the arc
edges the pad's shape kept, `arc_edges` in each pad's reply). The outline is drawn as a region the way
lib_add_footprint_regions draws one, never added to the footprint, and
linked to the pad as its custom shape.

Verified live on AD 26.12.2.8, on a scratch copy of
a library:

1. An L outline (80 x 60 mil, a 20 mil leg): the pad reads `custom`,
   Altium draws the L, and after save, close and reopen the pad still
   reads `custom` with no region left in the footprint.
2. A comb outline with three fingers: one custom pad.
3. A 100 mil square under a half circle of radius 50 mil: 100 x 150 mil.
   The pad's shape keeps the arc as an arc: `arc_edges` 1 of 4 segments
   (AD 26.12.2.8, a scratch board; footprint pad 1 of 4 too). Altium's outline of the pad and of a
   plain region with the same outline match: the same 17 points, 0.43 mil
   off the true arc, areas within 0.004 sq mil. The flat steps Altium draws
   on the pad at low zoom are drawn on that region too.
4. A thru-hole custom pad: a hexagon 3.0 x 2.6 mm with `hole_size`
   1.0 mm reads `custom`, Multi Layer, hole 1.0 mm; seen from below in
   3D the hexagon is copper on the bottom side too, and after save,
   close and reopen it still reads `custom` with its hole (AD 26.12).
5. An L outline with no x, y: the anchor lands inside the copper, not
   in the notch where the outline's box has its middle.
6. Free pads on a board through pcb_place_custom_pads (AD 26.12.2.8,
   a scratch board): an L 2 x 1.5 mm with 0.1 mm outside and 0.2 mm
   inside corners on GND, the same L on the bottom layer with no name,
   and a hexagon with a 1.0 mm hole. All three read `custom` (the
   hexagon Multi Layer with its hole, the L on GND), Altium draws the
   rounded L and the hexagon, and after a save with the tab closed and
   opened again all three still read `custom` with no region left on
   the board. A pad on a net
   the board does not have is skipped and named.

## 94. Sensor electrodes as custom-shaped pads

No new Altium identifier: lib_create_electrode makes the footprint, its
custom pads (step 93) and, for a meander, its tracks, then turns paste off
on each pad through lib_set_pad_properties.

Verified live on AD 26.12.2.8, on a scratch copy of
a library, each looked at in Altium:

1. Interdigitated, 8 fingers a side, 0.2 mm fingers and gaps, 5 mm long:
   two custom pads, combs interleaved, 0.2 mm measured, about 1.7 pF
   estimated on FR-4.
2. Slider, 5 segments with two teeth each side: five pads, 0.5 mm apart.
3. Wheel, 3 sectors, 20 mm across with an 8 mm hole: three pads, straight
   0.5 mm gaps.
4. Meander, 6 runs of 10 mm: two pads and 11 tracks.

## 95. A forced compile saves only its own project's sheets

No new Altium identifier: `SaveProjectSheets` (`Main.pas`) walks the
target project's members and hands each schematic sheet and harness file
to the existing `SaveOneDocByDocRef` in its edited-only scope, so only a
document the editor marks modified or a tool edited is written, and the
Saving switch holds it back as before. `ForceRecompileIfRequested` and
`Proj_ForceRecompile` call it instead of `SaveAllDirty`.
`proj_force_recompile` takes an optional `project_path` and reports
`sheets_saved`. No file is opened to decide what to save.

Reproduced first on the previous script, AD 26.12.2.8, with only scratch projects
open: unsaved edits in project A's sheet, project B's sheet and a free
schematic, then `proj_get_nets` on A with `force_recompile`. It saved B's
sheet, the free schematic, a free board and three documents of two other
open projects.

Verified live on the script of that change, same Altium, file times compared before and
after each call:

1. The same three edits, the same call on A: A's sheet written, B's sheet
   and the free schematic left unsaved, nothing else among 996 watched
   files changed.
2. A 30-document project with device sheets and harness files, one sheet
   and its board edited, `proj_force_recompile` with its `project_path`:
   the sheet (and Altium's own preview of it) written, the board not,
   `sheets_saved` 1, compiled.

## 96. A save that writes nothing is reported

No new Altium identifier: `SaveOneDocByDocRef` (`Main.pas`) already read
the file's age before and after `DoFileSave`; when it did not move, the
document is now named in the reply's `writes_failed_at` (`save:<file>`)
through the existing `NoteWriteFailed`. Altium clears `Modified` after a
save it could not write, so the age is the only witness. A file already
written in the two-second step the save began in is not reported, as a
second save would leave the same age.

Reproduced first on the previous script, AD 26.12.2.8: a scratch sheet
made read-only, edited, `proj_force_recompile` with its `project_path`.
Altium showed "Access to the path ... is denied", the file was not
written, and the reply said `sheets_saved` 1 with no warning.

Verified live on the script that added the warning, same Altium and sheet:

1. Read-only: the file not written, the reply `writes_failed` 1 with
   `save:ASheet.SchDoc`.
2. Writable again, about a second later: the file written, no
   `writes_failed`; the other project's sheet and the free schematic
   unchanged.

## 97. Draw modes, the display unit, fill and region masks, picks, layer facts, the command launcher, physical designators

New Altium identifiers: `DrawMode` on the PCB system options;
`DisplayUnit` written on a board; on a fill and a region
`SetState_SolderMaskExpansion` / `SetState_PasteMaskExpansion`, the mode
getters and setters and `GetState_PasteMaskEnabled` /
`SetState_PasteMaskEnabled`; `IsFreePrimitive` on any board object;
`ChooseLocation`, `GetObjectAtCursor` and
`GetObjectAtXYAskUserIfAmbiguous` on a board; `String2Layer`,
`SignalLayerCount`, `LayerIsUsed` and the electrical layer iterator;
`Client.CommandLauncher.LaunchCommand`; `DM_FullPhysicalDesignator` and
the full logical and calculated designators per physical document.

Verified live on AD 26.12.2.9 on scratch copies of a board, a PCB library
and a flat project, each closed without saving unless a step below saves
it:

1. Draw modes: all eleven kinds read; track draft and via hidden read back
   by a second call, every other kind unchanged, all put back. A kind or
   a mode not offered is refused before anything is written, and a good
   option beside it is not written. The same in a library.
2. Display unit: `Board.DisplayUnit` reads the other way round from the
   TUnit names. Written 0 the status bar showed mm, written 1 it showed
   mil, on a board and in a library, so the unit is written by its raw
   number. mm, mil and toggle each read back, and the status bar showed
   the unit asked.
3. Fill and region mask: the modes, then the values (from the rule a
   value switched the mode to manual; a value beside another mode for its
   mask and a non-number were refused), no fault from the value setters.
   A manual paste written with the paste tick off read back manual but
   Altium saved it as no paste mask (the saved mask record said None and
   a reopen read mode 0); with the tick turned on the saved record said
   Manual, -2 mil, and a save, close and reopen read every mode and value
   back, the paste included. The tick written off reads off; a manual
   paste mode turns it on again.
4. In a library, `lib_set_footprint_mask`: modes, values, `kind=fill`
   alone, a contradiction refused with nothing written, and another
   footprint by `footprint_name`; every field kept over save and reopen.
5. `IsFreePrimitive`: true on a placed fill and a free track, false on a
   part's pad; a write is reported failed.
6. Picks, on a board and in a library: a click on a point comes back with
   x, y and the origin; Esc comes back cancelled. A click on a pad with
   every kind allowed answered the pad once and its part once (a click
   inside a placed part can answer the part); with kinds pad it answered
   the pad, with kinds track no pad. `object_at` found the pad at its
   centre and nothing far outside the board. Each returned filter found
   the object again. Nothing was modified.
7. Layer facts: the signal layer count equals the layout model's, the
   electrical layers come in stack order, used mechanical layers past 16
   are listed; `String2Layer` takes the long names (Top Layer, Mechanical
   Layer 2) and answers 0 for TopLayer or an unknown word.
8. The command launcher ran `PCB:Zoom Action=Redraw` in the copy's view;
   no command and the scripting system's own commands are refused.
9. Physical designators on a flat project: 85 components, the full
   physical designator equal to the physical one, the designator filter
   and not_found right, pin nets equal to the connectivity read, 0.39 s.

Not run: a multi-channel project for the physical designators, AD 25.

## 98. A via's IPC-4761 type, named and written

New Altium identifier: `ViaStructureType`, written on a board via and on a
footprint via (`ViaStructureSet`, `Utils.pas`) and read back through the
members `pcb_via_structures` already used (`ViaStructure`,
`StructureType`). The number is the via's place in Altium's Via Features
list (0 None ... 12 Type7), measured against vias set by hand in the
Properties panel. Writers: `lib_set_via_properties` and
`lib_add_footprint_vias` (`structure_type`), rows `pcb/via` and
`pcblib/via`. Readers add `structure` and `structure_label`; a via with no
type reads 0, not -1 (#511).

Verified live on AD 26.12.2.9, on scratch copies of a board and a library,
closed without saving afterwards:

1. A board via written 5 and another 9 with tenting in the same row:
   both read back, no other via changed, the first via's tenting and mask
   source unchanged. 13 refused by rows.py; sent raw, the field was not
   written. Kept after save, close and reopen; `none` set it back to 0.
2. Thirteen footprint vias made with 0 to 12 and one Type7 with tenting
   off: all typed, each read back with its name, tenting kept off;
   `type8` refused that via. `lib_set_via_properties` by name: 3 to 11;
   `type8` refused. Kept after save, close and reopen.
3. The type does not tent a via or change its mask: Type1a vias on a
   rule mask still read tenting off.

Not tried on AD 25.

## Still open, and not blocking

* **Redo doubles a placed schematic object.** Measured 2026-10-30 on a
  scratch sheet: one `sch_place_net_label` call, Undo (0 labels), Redo, 2
  labels at the same spot; ten in one list call came back as 20. The
  handlers register each new object twice, `RegisterSchObjectInContainer`
  and then the `SCHM_PrimitiveRegistration` robot message, and Altium's
  Redo replays both (44 sites). Undo itself removes the object once.
  Which of the two to drop needs a live check that Undo still takes it.

* **#23** font size: the importer places symbol text but not its height.
  Altium's font size is not in mils and the conversion is undocumented,
  so the source range is reported rather than guessed. Calibrating it
  needs a live measurement.
* **#39**, three items that need a live session before any change:
  a `>` or `<` in a `pcb_create_design_rule` scope raised a parse modal
  and left a rule Altium later called incorrectly defined; Board Outline
  Clearance rules read `Gap` 0 while the real value sits in a per-object
  matrix no documented property reaches; and 3D bodies deleted with
  `lib_delete_footprint_primitives` came back on the next save. The
  first is now refused before sending when a comparison sits unbracketed
  next to And, Or, Xor or Not (step 31), and the last is fixed by step 35.
  The Gap reading came from the descriptor, which says 0 whatever the rule
  holds; the readers now add `gap_mm` from the rule (step 36). The
  per-object table itself is still not exposed to scripts.


## Generic property rejection on Altium 21 (live verified)

The same reads stopped polling on Altium 26.10.1.6 before this change:
`Text` on a parameter set, `IsHidden` on a net label, and `IsHidden` on a
wire. `IsHidden` is now accepted only on pins, parameters, designators, sheet
names and sheet file names, the types whose interface declares it; `Text` is
refused on the types whose interface has none, wires among them. Repeat
steps 3 to 7 on AD 26 with the wire included.

Verified on AD 26.10.1.6 with the script from commit 57760ac: the three reads return
empty fields listed under `properties.unreadable`, `IsHidden=true` on a wire
is refused under `properties.unknown`, `IsHidden` reads and writes on
parameters, and the bridge answered `app_ping` after each call.

Recorded on Altium 21.4.1.30: `IsHidden` on `eNetLabel` and `Text` on
`eParameterSet` opened an undeclared-identifier dialog and stopped polling.
The fix guards reads and writes before accessing those members. It does not
claim a complete property capability table for every Altium version.

Unsupported query fields remain empty and are listed in
`properties.unreadable`; other requested fields remain available. Unsupported
writes are listed in `properties.unknown` and are not reported as applied.
Single creation returns `UNSUPPORTED_PROPERTY` with the property and object
type in the error message. Batch creation rejects only that item, without
registering it, and includes `reason: "UNSUPPORTED_PROPERTY"`, `property`,
`object_type`, and the zero-based `index` in `failures`. Valid items continue.
This preflight covers the guarded Text, IsHidden and TextColor combinations, not every
unknown property. Existing inputs and successful response fields are unchanged.

Use visible net labels with `Text`; do not hide them with `IsHidden`. Query a
parameter-set directive's coordinates without `Text`. The bridge does not
substitute a different field for the rejected property.

Live verification of commit `89c017f` on Altium 21.4.1.30 passed on
2026-09-29 after a full Altium restart. The deployed Generic.pas SHA-256 was
`36f9c0dde95de366a1b0ea60bc653793ed6f915c1c7714d08ee20bb791aef57e`.

- Unsupported reads returned empty fields plus unreadable diagnostics, while
  coordinates and the directive Name remained readable.
- Single writes returned success=false with unknown-property diagnostics;
  batch writes reported both rejected properties in their diagnostic list.
- Both single creates failed without changing object counts. The mixed batch
  returned created=2, failed=2, total=4, with failures at indexes 0 and 2 and
  the expected property/type. Queries confirmed only the valid objects existed.
- Ordinary parameter IsHidden read back false, true, then false after restore.
- Pings and valid queries succeeded after every rejecting call. No error modal
  or polling restart was needed. The recorded response assertions passed.
- Free Pascal execution remains separately pending: local FPC is absent and
  the upstream GitHub run is action_required with no jobs executed.

For future acceptance runs, close unrelated design documents first or retain
byte-for-byte backups. The bridge's save-all operation rewrites open clean
schematics too; it must not be treated as a no-op just because app_context
reports no unsaved documents.

Repeatable acceptance, on a disposable schematic only:

1. Save normal work, install the candidate scripts, restart Altium (scripts
   are cached), start the bridge, and confirm `app_ping` succeeds.
2. Create an ordinary visible net label and parameter-set directive. Record
   their count and positions. Query valid label Text and directive coordinates.
3. Query `IsHidden` on the label and `Text` on the directive, each alongside
   coordinates. Expect empty unsupported fields, unreadable diagnostics, and
   unchanged valid coordinates. Neither call may open a modal or stop polling.
   Do the same for `IsHidden` and `Text` on a wire.
4. Attempt those writes with `obj_modify`, single and with `items`. Expect
   failure diagnostics, unchanged objects, and no modal. These operations
   preflight the complete assignment list for known unsupported Text,
   IsHidden and TextColor pairs before writing any other field. Unknown
   names outside that preflight retain the existing partial-write semantics.
5. Attempt each unsupported pair through `obj_create`, single and with `items`.
   Verify failed objects are absent. In a batch containing invalid, valid,
   invalid, and valid items, expect two creations, two indexed failures and
   no property diagnostic leaking from one item into another.
6. Exercise IsHidden on an ordinary parameter supporting visibility and
   confirm read/write behaviour is unchanged. Restore its original value.
7. After each rejection, run `app_ping` and a valid query. Both must complete
   without dismissing an error or restarting the polling loop.

Record exact Altium and bridge versions, responses, and object counts. Offline
source guards and Free Pascal tests do not establish live Altium acceptance.

## TextColor property rejection

Recorded on AD 21.4.1.30 with script 2026-10-01 revision 1 on 2026-10-03:
`obj_query` on an existing `ePowerObject` with `Text,Color,TextColor` raised
`Undeclared identifier: TextColor` at the generic getter and stopped polling.
The setter had the same unguarded access. See issue #37.

The script from this change allows TextColor only on ports, sheet entries
and harness entries and uses their typed interfaces. Altium's [schematic API
reference](https://www.altium.com/documentation/altium-dxp-developer/schematic-api-design-objects-interfaces-reference)
documents those owners; power objects use Color. The bridge never substitutes
Color for a rejected TextColor request.

Queries retain other fields and report unsupported TextColor under
`properties.unreadable`, including project scope. Filters using a known
unsupported property return no match before reading it; an empty expected
value must not turn an unreadable property into a match. Modifications reject
the complete assignment list before applying a positional or other write.
Creation retains the existing single error and indexed batch-failure formats.

Repeatable live acceptance on disposable documents:

1. Reload the script project and verify ping reports the version at the top
   of this document. Create a
   power object, a net label, a port, and a sheet symbol with a sheet entry.
2. Query TextColor alongside valid fields on the power object and net label.
   Expect empty TextColor fields with unreadable diagnostics. Repeat with
   document and disposable-project scopes.
3. Filter the power object with `TextColor=` and `TextColor=128`. Expect no
   matches, including a delete using that filter; verify the object remains.
4. Attempt `Color=123|Location.X=100|TextColor=128` through single and batch
   modification. Expect rejection diagnostics and unchanged Color/position.
   Include a valid independent batch item and verify it completes.
5. Attempt single creation and a mixed batch containing two unsupported
   power-object items and two valid items. Expect no invalid objects, two
   indexed failures, and exactly two valid creations.
6. Read/write/read TextColor on a port and sheet entry. Save ONLY the scratch
   document, close/reopen it, and verify persistence. Harness-entry support
   must be checked on a fixture that actually contains one; it is not exposed
   by the current generic object-type mapping.
7. Ping and perform a valid query after each rejection. No error dialog,
   debugger stop, or polling restart may be needed. Restore editor focus and
   close the disposable documents at the end.

Live results for this candidate are recorded below once performed.

## Fresh-destination footprint export on Altium 21

Validated on Altium 21.4.1.30 on 2026-11-08 using neutral disposable libraries.
The candidate export handler was temporarily substituted into an installed
AD21-compatible bridge; a compiled unit stamp confirmed the loaded revision.
The Python tools came from the isolated current-upstream worktree. This is
handler acceptance on that host, not deployment of the entire upstream bridge
or verification on AD25/26.

- Explicit-source and focused-source exports to the source path were refused.
- Existing closed and already-open destinations were refused. Invalid extension,
  missing directory and missing footprint requests also returned errors.
- With another library in front, an explicit source path selected the intended
  library. A successful new export closed normally without discarding changes.
- Reopening the output showed exactly one requested footprint. All three pad
  records (SMD, drilled and slotted) and the STEP body metadata matched the source.
- The source, existing destination and other open library kept their file hashes.
  Scratch documents were closed without saving; the original installed script
  was restored afterward. Production design files were not used as fixtures.

The handler rejects recorded copy/alignment write failures before saving and
keeps any partially created destination marked dirty. That rejection is covered
by offline source guards; an Altium alignment fault was not deliberately induced.
A failed destination can remain open for inspection. The error promises that
this export call did not save it, not that a later save-all cannot do so.

These checks compare native readback, not rendered 3D output or byte-for-byte
STEP payload identity. Other Altium versions and unsaved source libraries need
separate native coverage. Existing destinations are intentionally never replaced.

## 99. Version checks, names of directives, copy, restart project

No new Altium identifier. `DM_ExistingViolationCount` is asked from AD 26
(AD 25.7 lacks it), `ViaStructureType` is written from AD 26, and
`ViaStructure` is read from AD 25. `IsMirrored` is asked only of the types
in `sch_members.py`. Ran live on AD 26.12 on scratch documents:

1. `obj_query` of `IsMirrored` on a wire answers unreadable and the loop
   goes on; on a part, label, net label, power port, cross-sheet connector,
   parameter and designator it reads false.
2. A parameter set and a probe are found by `Name=` and renamed.
3. `obj_copy` of a parameter set changes the Windows clipboard.
4. A restart names the script project the last ping reported.

Not run: AD 25.7, a script project opened from an unregistered folder.

## 100. Multi-board designs

New identifiers: `DM_PartUniqueId` and `DM_LogicalPartDesignator` on a
net's pins in a multi-board schematic, and the process
`MultiBoardAssembly:ExportPart`. Ran live on AD 26.12 on a scratch copy of
Altium's Mini PC example (three board projects, two memory modules built
from one of them):

1. `proj_multiboard_connections` names 4 modules with their boards and
   572 connections, each pin with the net it carries on its board.
2. `proj_multiboard_audit` reports no errors on the example. With the
   WiFi board's 3V3 power ports changed to GND it reports power_to_ground
   at J13.2, J13.52, P1.2 and P1.52, and nothing else; closed unsaved, the
   audit is clean again.
3. `proj_export_multiboard_step` writes the assembly to STEP (95 MB, 222 s)
   and Parasolid (67 MB, 204 s) with no dialog, and refuses an existing
   file without `overwrite`.
4. `proj_close` of a board of the design reports the multi-board project
   and the other boards under `closed_with` and succeeds; closing the
   multi-board project lists its three boards there.

Not run: AD 25, a design whose boards are not open, a harness or cable
between modules.

## 101. A pad's own mask and paste shape

New: `mask_shape` and `paste_shape` on every pad read (`lib_get_pad_geometry`,
the `lib_set_pad_properties` reply), each with a `top` and a `bottom` side,
and `mask_shape` / `paste_shape = "expansion"` on `lib_set_pad_properties`
and `lib_set_pad_geometry` rows. A pad can hold a shape of its own on a mask
or paste layer; Altium then draws that shape instead of the copper grown by
the expansion, so no expansion value changes the opening.

1. **Fresh pad.** Add an SMD and a thru-hole pad to a scratch footprint:
   all four sides read `expansion`.
2. **Reset.** On a pad holding a shape of its own on its top mask (read
   as e.g. `rectangular`), `lib_set_pad_properties mask_shape=expansion`:
   `mask_shape.top` reads `expansion`, `all_writes_ran` true. Save, close
   and reopen the library: it still reads `expansion`.
3. **Refusal.** `mask_shape=rectangular` is refused before anything is
   sent.

## 102. Read-only files are not saved

New: a save asks first whether the file is marked read-only on disk. One
that is gets no save, so Altium raises no "Access to the path ... is denied"
box, and the reply names it in `read_only_not_saved`.

1. **Save all.** Open a scratch project with two sheets, mark one file
   read-only, draw a wire on it, `app_save_all`: no dialog, `saved` false,
   the sheet under `read_only_not_saved`, `read_only_unsaved` 1.
2. **Close.** `proj_close` with save is refused, the project stays open and
   the wire is still on the sheet.
3. **Writable again.** Clear the attribute, `app_save_all`: `saved` true.
   Close and reopen: the wire is there.

## 103. A named library is the one worked on

New: a command given `library_path` refuses a path that is neither open nor
on disk (`LIBRARY_NOT_FOUND`), and one whose library Altium does not bring
forward (`WRONG_LIBRARY`, naming the active document).

1. **No such file.** `lib_get_footprints` with a path that does not exist, and
   with a bare file name: refused, and `app_list_documents` lists no new
   library.
2. **The right one.** With two PcbLibs open and a schematic in front,
   `lib_get_footprints` on each lists that library's own footprints.
3. **Symbols too.** `lib_delete_component` with a SchLib path that does not
   exist is refused and opens nothing.

## 104. Reading a saved project file leaves the open sheets alone

Changed: after a document is removed from a project, the copy of the project
file Altium loads to check it stands among stand-in files under the
workspace, so it no longer shares the project's open sheets.

1. **Exports.** Open a scratch project with all its sheets, export three of
   them with `proj_export_image`, then `proj_get_differences`: as many
   matched components as before.
2. **Unsaved edits.** Put a net label on an open sheet, remove an OutJob from
   the project with `proj_remove_document`: `success` true, the label is
   still there, and the same sheet is in front.
3. **Nothing left.** The workspace has no `project_read` folder afterwards.

## 105. A placed part gets its own id

Changed: a part loaded from a library gets a new UniqueId before it joins a
sheet, in place of the one stored in the library.

1. **Two sheets.** Place the same symbol from a .SchLib on two empty sheets.
   `obj_query` with `properties=UniqueId` reads a different id on each.
2. **A swap keeps the id.** Place both units of a two-part symbol and note
   their ids. Swap each with `proj_replace_component` and a `library_path`:
   `unique_id_kept` is true and both ids are as they were.
3. **Other sources.** Repeat step 1 with a part from a DbLib and one from a
   Workspace.

## 106. Two symbols never get the same name

Changed: `lib_create_symbol` and a batch rename refuse a name another symbol
of the library has. Case is ignored, as Altium does when it saves.

1. **Create.** In a scratch .SchLib create `AA`, then `AA` and `aa`: the last
   two answer `NAME_EXISTS`. Save and reopen: one `AA`.
2. **Batch.** With `A`, `B` and `C`, rename `A` and `B` both to `X`: one is
   renamed, the other is in `failures`.
3. **Order.** With `A` and `B`, rename `A` to `B` and `B` to `C` in one call:
   both are renamed, and each keeps its own description.
4. **Case only.** `lib_rename_component` from `A` to `a` succeeds.

## 107. A board filter is split once for the whole walk

Changed: `obj_query`, `obj_modify` and `obj_delete` on a board split the
filter once and reuse the last answer for an equal value.

1. **Query.** On a scratch board query tracks with `Width=10`, `Width=10,0`,
   `Width!=10|Layer~Mid*` and `Net=GND|Width>=8`: the matches are the ones an
   unfiltered query gives when checked by eye or by script.
2. **Modify.** Set `Width=11.5` on `Width=10|Layer=TopLayer`: only top tracks
   of 10 mil change.
3. **Delete.** Delete vias with `HoleSize<12|Net=GND`: the rest stay.
4. **Pads.** Run `pcb_run_drc` on a board with parts whose same-net pads
   overlap: the pairs are the same as with the previous build.

## 108. Pins and pads are matched through the footprint's pin map

Changed: `project.get_connectivity_batch` gives each part's `pin_map`,
`obj_crossref_net` and the check after a board update follow it, a map may
put one pin on several pads, and `lib_link_footprint` takes `pin_map`.
Run live on a scratch copy of an example project and scratch libraries.

1. **Map read.** Compile a project: every part with a footprint has a
   `pin_map`, and the board check reports no mismatch.
2. **Swapped pins.** Set `FootprintPinMap=(1:2),(2:1)` on a two-pin part and
   recompile: `obj_crossref_net` on its net answers `in_sync` false and
   names the pin with its pad, as in `C1.2 (pad C1.1)`.
3. **Link.** Link a symbol with pins A and K to a footprint with pads 1 and
   2: refused without a map, refused with a map to a pad that is not there,
   linked with `{"A": "2", "K": "1"}`, and the map reads back.
4. **One pin, two pads.** Link with `{"A": "2", "K": ["1", "3"]}` on a
   three-pad footprint: it reads back as `(A:2),(K:1, 3)`.

## 109. A text is moved, not only its anchor

Changed: `rows_write` and `rows_create` on board and library texts,
`pcb_copy_component_placement`, `pcb_scale`, `pcb_place_components` and
`pcb_update_footprints_from_library` move a text with `MoveByXY`. New
property `AdvanceSnapping` on board text (on for a justified text).
`pcb_set_text_visibility` tells the editor which parts changed.
Run live on a scratch copy of an example board and a scratch library,
except the footprint update and the text of a newly placed part.

1. **Move.** `rows_write` x and y of every designator, 10 mil each way: left,
   bottom, right and top move by the same 10 mil.
2. **Order.** The same with `rotation` before and after x and y: every text
   lands at the x and y given.
3. **Justified.** Set `AdvanceSnapping=true|TTFInvertedTextJustify=5` on a few
   designators and repeat both: nothing goes back, `failed` is 0.
4. **Hide.** `pcb_set_text_visibility(designators=False)`: the names are gone
   from the screen at once and the board shows as changed.

## 110. Altium 20

Altium 20.0.13 has no `FileName` on a server document and no `LineStyle` on
a rectangle, and reading either stopped the loop. The file name is now read
from Altium 21 on. Altium 23.3.1 has no `LineStyle` on a rectangle either, so
that is read from Altium 25 on. The contributor ran the document, ERC and DRC tools on
20.0.13; the cut-off at 21 and the front check were set afterwards and have
not run there. Altium 21 and 22 are not measured. The steps below ran on
AD 26.12 on two scratch sheets.

1. **Two files of one name.** On AD 26, open two sheets of the same name from
   two folders and call `app_set_active_document` with each full path: the
   sheet named is in front and `file_path` is its path.
2. **Line style.** `obj_query` for `LineStyle` on a rectangle: a number on
   AD 26, listed under `properties.unreadable` before AD 25. There
   `design_audit_schematic` on a sheet with a large unfilled rectangle names
   it in `unread`, and `sch_place_group_box` says the style was not applied.
3. **Close.** `app_close_document` on one of the two sheets: that one closes
   and the other stays open.

## 111. Rules, pours, stitching and numbering

Measured by the contributor on AD 23.3.1 and repeated on AD 26.12 with a
scratch board and two sheets; the cutout in step 4 ran on AD 23.3.1 only.

1. **A rule off and on.** Two tracks nearer than the clearance rule:
   `pcb_set_rule_properties(enabled=False)` answers `drc_enabled: false`, and
   neither `pcb_run_drc` nor `pcb_layout_audit` lists them. On again, both do.
2. **Net scope.** One clearance rule each for the same net, different nets and
   any net: `pcb_get_design_rules` gives the `net_scope` of each.
3. **A changed pour.** With `pcb_polygon_repour_mode` at `never` (put it back
   afterwards), delete the vias in a pour: `pcb_run_drc` answers
   `MODIFIED_POLYGONS` with the pour's name and no dialog opens. After
   `pcb_repour_polygons` it runs.
4. **Stitching.** With a fill and a solid region of another net and a cutout,
   `pcb_place_stitching_vias` puts no via in any of them.
5. **Numbering.** With R1 locked, `proj_annotate` gives no other part R1; an
   unknown `order` is refused.
6. **One pin on two nets.** R1 on two sheets with different nets:
   `proj_get_nets` names it in `conflicts`.
7. **Net names with a space.** Nets `DATA 1` and `DATA1`: `pcb_net_figures`
   for the first lists that one only, with `complete: true`.

## 112. A swap's parameters, and a slow first load

Ran on AD 26.12 with a scratch library and sheet.

1. **Preview.** Place a symbol with parameters a second one lacks, and one
   both have with another value. `proj_replace_component` with `dry_run=True`
   and some of them in `keep_parameters` lists `parameters_not_on_new_symbol`,
   `parameters_kept` and `parameters_changed`, and changes nothing.
2. **Swap.** The same call without `dry_run` gives the same lists. After
   `sch_reload_document` the kept ones are on the part, and the value both
   have is the new symbol's.
3. **First board after a start.** Start Altium and the loop, open nothing,
   then `proj_create` and `app_create_document` of kind `PCB`: it answers
   with the board, however long the editor loads, and no crash is reported.

## 113. Window reads, a width batch and two DRC reports

Ran on AD 26.12 with a scratch board: nets `BUS A` and `BUSA`, four tracks,
two vias and one pour.

1. **Scoped read.** `pcb_read_geometry` with `nets=["BUS A"]` and
   `routes_only=True` gives the same tracks and via as `pcb_get_copper` has
   on that net, and nothing of `BUSA`. With `bounds`, `include_neighbors` and
   one net, the pour comes back with `target` false. Another board's path in
   `expect_file` is refused.
2. **A stale row.** `pcb_batch_track_widths` with `apply=True` and a wrong old
   width in the last row stops at `preflight`, names the row, and every track
   keeps its width.
3. **A good batch.** With `repour_names`, it ends at `verified`; `obj_query`
   reads the new widths on those tracks only, and `backup` exists.
4. **Two reports.** `pcb_run_drc` before and after gives two files;
   `pcb_compare_drc_reports` lists one width violation added and one removed.
5. **The window check.** `pcb_check_window` at the pour's own clearance lists
   no clearance finding.
6. **Sheet counts.** `obj_query` over a project with `require_all_sheets=True`
   says `complete`; with a sheet closed it says `INCOMPLETE_PROJECT_READ`.
