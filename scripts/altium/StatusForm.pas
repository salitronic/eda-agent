{ SPDX-License-Identifier: Apache-2.0                                   }
{ Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>                                      }
{..............................................................................}
{ StatusForm.pas - DFM-backed MCP dashboard.                                  }
{                                                                              }
{ Modern dark UI with:                                                        }
{   - Status pill (dot color + label + spinner glyph during in-flight calls)  }
{   - Four KPI cards (uptime, requests, busy time, idle timeout)              }
{   - Inline last-error display                                                }
{   - Prominent "Open Dashboard" button (writes a sentinel the Python bridge  }
{     watches and opens the user's default browser at the web dashboard)      }
{   - Pause / Cancel-current / Renew / Clear / Detach action row, and the   }
{     Saving switch, which stops every save the bridge makes (kept across   }
{     restarts in saving.json in the workspace)                             }
{   - Filter box + Hide-pings / Only->100ms / Always-on-top toggles           }
{   - Log tab with newest-on-top entries, request-ID column, inline error    }
{     detail rows, free-text filter                                            }
{   - Perf tab with per-command stats, sorted by max duration desc            }
{   - Config tab: the user's choices for the bridge, kept across restarts in  }
{     preferences.json in the workspace: component value format, read-only  }
{     edits, deleting, closing documents, interface automation and keeping  }
{     the board in view                                                      }
{                                                                              }
{ State lives in module-level TStringLists, function locals avoid fixed-size  }
{ arrays per [[delphiscript_fixed_string_array_bug]]. Module-level fixed-size }
{ arrays are still safe (no function-return slot to clobber) but we use       }
{ TStringLists for the perf table so the cap can grow past 64 cleanly.        }
{..............................................................................}

Var
    HidePingsFlag    : Boolean;
    OnlySlowFlag     : Boolean;
    AlwaysOnTopFlag  : Boolean;

    { Pause: when True, Dispatcher's poll loop skips ScanForRequestFile.    }
    PausedFlag       : Boolean;

    { Renew: set by the Renew button, consumed once by the Dispatcher to    }
    { reset its real idle deadline (LastActivityMs). The form's             }
    { LastActivityTick alone only moves the visible countdown, not the      }
    { actual auto-shutdown timer that lives local to StartMCPServer.        }
    RenewRequested   : Boolean;

    { Spinner state. SpinnerFrame indexes into a 4-phase moon glyph cycle. }
    SpinnerFrame     : Integer;
    InFlightCommand  : String;
    InFlightStartMs  : Cardinal;
    InFlightActive   : Boolean;

    { Free-text filter applied at WRITE time to mmo_Log.Lines. Empty = no   }
    { text filter. Changing the filter only affects new entries; old ones   }
    { stay until you click Clear log. (We used to keep a TStringList buffer }
    { and re-render on filter change, but DelphiScript's TStringList API is }
    { broken in too many spots, .Insert and .Clear undeclared, typed-param   }
    { dispatch loses methods, empty-literal arguments trip the parser; the  }
    { committed pattern wrote straight to mmo_Log.Lines and we're back to    }
    { that.)                                                                 }
    FilterText       : String;

    { Perf table - parallel TStringLists. Lists grow with the command set. }
    PerfNames        : TStringList;
    PerfCountStrs    : TStringList;
    PerfTotalStrs    : TStringList;
    PerfMaxStrs      : TStringList;

    { Idle-timeout state (mirrored from Dispatcher for the Renew button). }
    LastActivityTick : Cardinal;

    { MCP liveness: GetTickCount at the most-recently-processed command.   }
    { Open Dashboard button only enables when this is within the last 60s. }
    LastPingMs       : Cardinal;
    OpenWebEnabled   : Boolean;

    { Altium's own tooltip timeout, put back when the form is hidden. Its  }
    { 2.5 s default hid a tip while the pointer was still on the button.  }
    SavedHintHidePause : Integer;
    AltiumUiLanguage : String;
    CurrentUiLanguage : String;
    LanguageMode : Integer;
    LastNoticeText : String;
    CopyCommandDone : Boolean;


{ Static UI constants: Altium's dark theme, read off AD 26.11's own      }
{ panels, status bar and buttons, so the form looks like one of them.    }
{ DelphiScript color literals are BGR-ordered Cardinals (8 hex digits      }
{ after the $); a malformed 7-digit literal bombs the parser without an   }
{ obvious error location, so always double-count.                          }
Const
    COLOR_BG_BASE       = $00353535;   { panel body }
    COLOR_BG_CARD       = $00404040;   { title strip, tab strip, status bar }
    COLOR_BG_ELEVATED   = $00545454;   { button }
    COLOR_BG_HOVER      = $00646464;   { button under the mouse }
    COLOR_BG_LOG        = $002B2B2B;   { log and input fields }
    COLOR_ACCENT_BLUE   = $00FFB363;   { #63B3FF in BGR }
    COLOR_ACCENT_AMBER  = $00589EE0;   { #E09E58 in BGR }
    COLOR_ACCENT_RED    = $005C5CFF;   { #FF5C5C in BGR }
    COLOR_ACCENT_GREEN  = $006BC464;   { #64C46B in BGR }
    COLOR_TEXT_BODY     = $00E5E5E5;
    COLOR_TEXT_MUTED    = $00A0A0A0;
    COLOR_TEXT_FAINT    = $00808080;
    COLOR_SPONSOR_BUTTON = $006E3A8A;  { #8A3A6E in BGR }
    COLOR_SPONSOR_HOVER  = $008A47A3;  { #A3478A in BGR }
    SPONSOR_URL          = 'https://github.com/sponsors/salitronic';
    SPONSOR_CLOSED_FILE  = 'sponsor_note_closed';
    UPDATE_FLAG_FILE     = 'update_available.flag';
    WAKE_READY_FILE      = 'wake.ready';

    MAX_LOG_LINES       = 2000;
    SPINNER_FRAMES      = 4;
    STATS_REFRESH_MS    = 2000;


Function UiText(Text : String) : String;
Begin
    Result := Text;
    If CurrentUiLanguage <> 'zh' Then Exit;
    { AD 24 interprets deployed DelphiScript source in its ANSI code page. }
    If Text = 'Auto' Then Result := #36319#38543
    Else If Text = 'Help' Then Result := #24110#21161
    Else If Text = 'idle' Then Result := #31354#38386
    Else If Text = 'poll timer did not start' Then Result := #36718#35810#35745#26102#22120#21551#21160#22833#36133
    Else If Text = 'paused' Then Result := #24050#26242#20572
    Else If Text = 'UPTIME' Then Result := #36816#34892#26102#38388
    Else If Text = 'REQUESTS' Then Result := #35831#27714#25968
    Else If Text = 'BUSY TIME' Then Result := #24037#20316#26102#38388
    Else If Text = 'AUTO-OFF IN' Then Result := #33258#21160#20851#38381#20498#35745#26102
    Else If Text = 'Dashboard' Then Result := #20202#34920#26495
    Else If Text = 'Pause' Then Result := #26242#20572
    Else If Text = 'Resume' Then Result := #32487#32493
    Else If Text = 'Renew' Then Result := #37325#26032#35745#26102
    Else If Text = 'Clear log' Then Result := #28165#31354#26085#24535
    Else If Text = 'Saving on' Then Result := #20801#35768#20445#23384
    Else If Text = 'Saving OFF' Then Result := #31105#27490#20445#23384
    Else If Text = 'Detach' Then Result := #26029#24320#36830#25509
    Else If Text = 'Hide pings' Then Result := #38544#34255#24515#36339
    Else If Text = 'Slow only' Then Result := #20165#24930#21629#20196
    Else If Text = 'On top' Then Result := #31383#21475#32622#39030
    Else If Text = 'Log' Then Result := #26085#24535
    Else If Text = 'Perf' Then Result := #24615#33021
    Else If Text = 'Config' Then Result := #35774#32622
    Else If Text = 'newest at top' Then Result := #26368#26032#35760#24405#22312#19978#26041
    Else If Text = 'Standalone:' Then Result := #29420#31435#21551#21160':'
    Else If Text = 'Finding eda-agent useful?' Then Result := #35273#24471' eda-agent '#26377#24110#21161#21527#65311
    Else If Text = 'Building it takes many hours of development and testing. Sponsoring helps fund new features and ongoing maintenance.' Then Result := #24320#21457#21644#27979#35797#38656#35201#25237#20837#22823#37327#26102#38388#12290#36190#21161#23558#29992#20110#26032#21151#33021#24320#21457#21644#25345#32493#32500#25252#12290
    Else If Text = 'PERMISSIONS' Then Result := #25805#20316#26435#38480
    Else If Text = 'Edits to designs' Then Result := #35774#35745#20462#25913#26435#38480
    Else If Text = 'Deleting' Then Result := #21024#38500#23545#35937
    Else If Text = 'Closing documents' Then Result := #20851#38381#25991#26723
    Else If Text = 'Menus, dialogs, keys' Then Result := #33756#21333#12289#23545#35805#26694#19982#25353#38190
    Else If Text = 'VIEW' Then Result := #35270#22270
    Else If Text = 'Keep board in view' Then Result := #32534#36753#21518#33258#21160#32553#25918#33267#35270#22270
    Else If Text = 'Lengths in' Then Result := #38271#24230#21333#20301
    Else If Text = 'VALUES' Then Result := #20803#20214#20540
    Else If Text = 'Component value format' Then Result := #20803#20214#20540#26684#24335
    Else If Text = 'None' Then Result := #19981#36716#25442
    Else If Text = 'DIALOGS' Then Result := #23545#35805#26694
    Else If Text = 'Tool dialogs' Then Result := #24037#20855#23545#35805#26694#22788#29702#26041#24335
    Else If Text = 'Automatic' Then Result := #33258#21160#22788#29702
    Else If Text = 'Manual' Then Result := #25163#21160#22788#29702
    Else If Text = 'CHECKS' Then Result := #26816#26597#39033
    Else If Text = 'Footprint vs drawing' Then Result := #23553#35013#19982#25968#25454#25163#20876#23610#23544#22270
    Else If Text = 'Symbol vs pin table' Then Result := #21407#29702#22270#31526#21495#19982#24341#33050#34920
    Else If Text = 'Symbol pins vs pads' Then Result := #31526#21495#24341#33050#19982#23553#35013#28938#30424
    Else If Text = '3D body vs drawing' Then Result := '3D '#27169#22411#19982#25968#25454#25163#20876#23610#23544#22270
    Else If Text = 'SPICE model file' Then Result := 'SPICE '#27169#22411#25991#20214
    Else If Text = 'Fab export' Then Result := #29983#20135#25991#20214#23548#20986
    Else If Text = 'DIAGNOSTICS' Then Result := #35786#26029
    Else If Text = 'Token count' Then Result := 'Token '#29992#37327#32479#35745
    Else If Text = 'ROUTING' Then Result := #24067#32447
    Else If Text = 'Routing discipline' Then Result := #24067#32447#35268#21017#25191#34892#26041#24335
    Else If Text = 'Enforced' Then Result := #24378#21046#25191#34892
    Else If Text = 'Advisory' Then Result := #25552#31034
    Else If Text = 'Altium autorouter' Then Result := 'Altium '#33258#21160#24067#32447#22120
    Else If Text = 'Not allowed' Then Result := #31105#27490
    Else If Text = 'Allowed' Then Result := #20801#35768
    Else If Text = '3D MODELS' Then Result := '3D '#27169#22411
    Else If Text = 'Basic 3D models' Then Result := #31616#21270' 3D '#27169#22411
    Else If Text = 'Copied' Then Result := #24050#22797#21046
    Else If Text = 'Copy log' Then Result := #22797#21046#26085#24535
    Else If Text = 'Copy performance data' Then Result := #22797#21046#24615#33021#25968#25454
    Else If Text = 'Copy startup command' Then Result := #22797#21046#21551#21160#21629#20196
    Else If Text = 'in order first run' Then Result := #25353#21629#20196#20986#29616#27425#24207#32479#35745
    Else If Text = 'command' Then Result := #21629#20196
    Else If Text = 'N' Then Result := #27425#25968
    Else If Text = 'avg ms' Then Result := #24179#22343' (ms)'
    Else If Text = 'max ms' Then Result := #26368#22823' (ms)'
    Else If Text = 'no dashboard running - copy the command below' Then Result := #20202#34920#26495#23578#26410#36816#34892#65292#35831#22797#21046#19979#26041#21629#20196#21551#21160#12290
    Else If Text = 'Window language. Click to cycle Follow Altium, Simplified Chinese and English.' Then Result := #31383#21475#35821#35328#12290#28857#20987#20381#27425#20999#25442#36319#38543' Altium'#12289#31616#20307#20013#25991#21644#33521#25991#12290
    Else If Text = 'a newer eda-agent is out: ask your AI assistant to update it' Then Result := #26377#26032#29256' eda-agent '#21487#29992#65292#35831#35753' AI '#21161#25163#26816#26597#24182#26356#26032#12290
    Else If Text = 'Sponsor' Then Result := #36190#21161
    Else If Text = 'Open github.com/sponsors/salitronic in your browser.' Then Result := #22312#27983#35272#22120#20013#25171#24320#21407#20316#32773#30340#36190#21161#39029#38754#12290
    Else If Text = 'Sponsor eda-agent on GitHub.' Then Result := #22312#32#71#105#116#72#117#98#32#19978#36190#21161#32#101#100#97#45#97#103#101#110#116#12290
    Else If Text = 'Close this note. It stays closed; the heart above the log keeps the link.' Then Result := #20851#38381#21518#19981#20877#26174#31034#27492#25552#31034#12290#21487#36890#36807#26085#24535#19978#26041#30340#24515#24418#25353#38062#25171#24320#36190#21161#39029#38754#12290
    Else If Text = 'Saving is allowed: the bridge saves documents when a command asks it to. Click to turn saving off, so edits stay unsaved in Altium until you save them yourself. Kept across restarts.' Then Result := #20801#35768#20445#23384': '#21629#20196#35201#27714#26102#26725#25509#20250#20445#23384#25991#26723#12290#28857#20987#21518#31105#27490#33258#21160#20445#23384#65292#20462#25913#30041#22312' Altium '#20013#65292#30452#21040#20320#25163#21160#20445#23384#12290#35774#32622#22312#37325#21551#21518#20445#30041#12290
    Else If Text = 'Saving is off: the bridge refuses every save, and its edits stay unsaved in Altium until you save them yourself. Click to allow saving again. Kept across restarts.' Then Result := #31105#27490#20445#23384': '#26725#25509#25298#32477#25152#26377#20445#23384#25805#20316#65292#20462#25913#30041#22312' Altium '#20013#65292#30452#21040#20320#25163#21160#20445#23384#12290#28857#20987#21487#37325#26032#20801#35768#20445#23384#12290#35774#32622#22312#37325#21551#21518#20445#30041#12290
    Else If Text = 'Stop handling commands from the AI. New requests wait until you resume (the AI may give up on them if the pause is long), and the bridge does not switch itself off while paused.' Then Result := #26242#20572#22788#29702' AI '#21629#20196#12290#26032#35831#27714#20250#31561#24453#24674#22797#65292#31561#24453#36807#20037#26102' AI '#21487#33021#25918#24323#35831#27714#12290#26242#20572#26399#38388#26725#25509#19981#20250#33258#21160#20851#38381#12290
    Else If Text = 'Start handling commands from the AI again.' Then Result := #24674#22797#22788#29702' AI '#21629#20196#12290
    Else If Text = 'Start the auto-off countdown again, so the bridge stays connected for another full period.' Then Result := #37325#26032#24320#22987#23436#25972#30340#33258#21160#20851#38381#20498#35745#26102#65292#35753#26725#25509#32487#32493#20445#25345#36830#25509#12290
    Else If Text = 'Disconnect the AI from Altium: the bridge stops and this window closes. Nothing is saved, so unsaved edits stay open in Altium.' Then Result := #26029#24320' AI '#19982' Altium '#30340#36830#25509#24182#20572#27490#26725#25509#65292#38543#21518#20851#38381#27492#31383#21475#12290#19981#20250#33258#21160#20445#23384#65292#26410#20445#23384#30340#20462#25913#20173#30041#22312' Altium '#20013#12290
    Else If Text = 'Open the web dashboard in your browser: design review, components, nets, libraries and the plan for the open project.' Then Result := #22312#27983#35272#22120#20013#25171#24320' Web '#20202#34920#26495#65292#26597#30475#24403#21069#39033#30446#30340#35774#35745#23457#26597#12289#20803#20214#12289#32593#32476#12289#24211#21644#35745#21010#12290
    Else If Text = 'The web dashboard is not running. Start it with the command at the bottom of this window, then this button opens it.' Then Result := 'Web '#20202#34920#26495#23578#26410#36816#34892#12290#35831#20351#29992#31383#21475#24213#37096#30340#21629#20196#21551#21160#65292#20043#21518#27492#25353#38062#21363#21487#25171#24320#20202#34920#26495#12290
    Else If Text = 'The view stays where you put it.' Then Result := #35270#22270#20445#25345#22312#24403#21069#20301#32622#12290
    Else If Text = 'Tool calls are not counted.' Then Result := #19981#32479#35745#24037#20855#35843#29992#30340' Token '#29992#37327#12290
    Else If Text = 'Keep this window in front of Altium''s other windows.' Then Result := #35753#27492#31383#21475#26174#31034#22312' Altium '#30340#20854#20182#31383#21475#21069#26041#12290
    Else If Text = 'What the bridge is doing now. Green: idle and ready. Amber: running a command, shown with its name and elapsed time. Grey: paused.' Then Result := #32511#33394#34920#31034#26725#25509#31354#38386#65292#29733#29632#33394#34920#31034#27491#22312#25191#34892#21629#20196#24182#26174#31034#21517#31216#19982#29992#26102#65292#28784#33394#34920#31034#24050#26242#20572#12290
    Else If Text = 'Version of the eda-agent scripts loaded in Altium.' Then Result := 'Altium '#24403#21069#21152#36733#30340' eda-agent '#26725#25509#33050#26412#29256#26412#12290
    Else If Text = 'How long this bridge session has been running in Altium.' Then Result := #26412#27425#26725#25509#20250#35805#22312' Altium '#20013#30340#36816#34892#26102#38388#12290
    Else If Text = 'Commands handled in this session, keep-alive pings included.' Then Result := #26412#27425#20250#35805#22788#29702#30340#21629#20196#25968#65292#21547#20445#27963#25506#27979#12290
    Else If Text = 'Total time Altium has spent running commands in this session. The rest of the time it is free for you to work.' Then Result := 'Altium '#22312#26412#27425#20250#35805#20013#22788#29702#21629#20196#30340#32047#35745#29992#26102#12290#20854#20313#26102#38388#21487#27491#24120#25805#20316' Altium'#12290
    Else If Text = 'Time left before the bridge stops on its own when no commands arrive. Every command starts the countdown again, and so does Renew. Amber under two minutes, red under 30 seconds; it does not run while paused. Double-click to switch auto-off off ("always on") or back on for this session; the config file is not changed.' Then Result := #26080#26032#21629#20196#26102#65292#20498#35745#26102#32467#26463#21363#20572#27490#26725#25509#12290#25910#21040#21629#20196#25110#28857#20987#37325#32622#37117#20250#37325#26032#35745#26102#12290#21097#20313#19981#36275#20004#20998#38047#26174#31034#29733#29632#33394#65292#19981#36275#19977#21313#31186#26174#31034#32418#33394#12290#26242#20572#26399#38388#20572#27490#35745#26102#12290#21452#20987#21487#22312#26412#27425#20250#35805#20999#25442#22987#32456#36816#34892#25110#20498#35745#26102#12290
    Else If Text = 'The latest error or notice from the bridge.' Then Result := #26725#25509#26368#36817#19968#26465#38169#35823#25110#36890#30693#12290
    Else If Text = 'Empty the command log below. Altium, the Perf tab and the session totals are not affected.' Then Result := #28165#31354#19979#26041#21629#20196#26085#24535#12290#24615#33021#32479#35745#21644#20250#35805#35745#25968#32487#32493#20445#30041#12290
    Else If Text = 'Show only new log lines that contain this text (any case). Changing it clears the log.' Then Result := #20165#26174#31034#21253#21547#27492#25991#26412#30340#26032#26085#24535#34892#65292#24573#30053#22823#23567#20889#12290#20462#25913#31579#36873#26465#20214#20250#28165#31354#26085#24535#12290
    Else If Text = 'Leave out the keep-alive pings the AI client sends every 30 seconds, so the log shows real work. Changing it clears the log.' Then Result := #38544#34255' AI '#23458#25143#31471#27599' 30 '#31186#21457#36865#30340#20445#27963#25506#27979#12290#20462#25913#27492#35774#32622#20250#28165#31354#26085#24535#12290
    Else If Text = 'Show only commands that took 100 ms or more, and every error. Changing it clears the log.' Then Result := #20165#26174#31034#32791#26102#33267#23569' 100 ms '#30340#21629#20196#20197#21450#25152#26377#38169#35823#12290#20462#25913#27492#35774#32622#20250#28165#31354#26085#24535#12290
    Else If Text = 'Commands as they run, newest at the top: time taken in ms, request id and command.' Then Result := #26597#30475#21629#20196#25191#34892#35760#24405#65292#26368#36817#19968#26465#22312#26368#19978#26041#12290#26174#31034#27627#31186#29992#26102#12289#35831#27714' ID '#21644#21629#20196#21517#12290
    Else If Text = 'Totals per command for this session: how many times it ran, and its average and longest time in ms.' Then Result := #25353#21629#20196#26174#31034#26412#27425#20250#35805#30340#25191#34892#27425#25968#12289#24179#22343#29992#26102#21644#26368#38271#29992#26102#65292#21333#20301#20026#27627#31186#12290
    Else If Text = 'Your choices for how the bridge works. Kept across restarts.' Then Result := #35774#32622#26725#25509#24037#20316#26041#24335#12290#35774#32622#22312#37325#21551#21518#20445#30041#12290
    Else If Text = 'How a component value is written when it is cleaned up. Kept across restarts.' Then Result := #25972#29702#20803#20214#20540#26102#37319#29992#30340#26684#24335#12290#35774#32622#22312#37325#21551#21518#20445#30041#12290
    Else If Text = 'Leave every value as it is written.' Then Result := #20445#30041#20803#20214#20540#30340#21407#26377#20889#27861#12290
    Else If Text = 'RKM code of IEC 60062: the letter in place of the decimal point, so a lost point cannot change the value. No unit.' Then Result := 'IEC 60062 '#30340' RKM '#20195#30721#65292#29992#23383#27597#20195#26367#23567#25968#28857#65292#30465#30053#21333#20301#12290
    Else If Text = 'A decimal point and an SI prefix, without the unit.' Then Result := #20351#29992#23567#25968#28857#21644' SI '#35789#22836#65292#30465#30053#21333#20301#12290
    Else If Text = 'A decimal point and an SI prefix, with the unit symbol. Resistors carry no unit, since the ohm sign cannot pass through the bridge.' Then Result := #20351#29992#23567#25968#28857#12289'SI '#35789#22836#21644#21333#20301#31526#21495#12290#26725#25509#26080#27861#20256#36882#27431#22982#31526#21495#65292#25152#20197#30005#38459#20540#30465#30053#21333#20301#12290
    Else If Text = 'Whether the AI may change designs. Read-only refuses every command that is not a read. EDA_AGENT_READONLY in the AI client''s config also makes it read-only, whatever this says.' Then Result := #25511#21046' AI '#33021#21542#20462#25913#35774#35745#12290#21482#35835#27169#24335#20250#25298#32477#25152#26377#38750#35835#21462#21629#20196#12290'AI '#23458#25143#31471#37197#32622#20013#30340' EDA_AGENT_READONLY '#20063#21487#24378#21046#21482#35835#12290
    Else If Text = 'Whether the AI may delete or remove anything: objects, parts, footprints, nets, sheets, rules, variants, layers, documents from a project, routing. Other edits still run.' Then Result := #25511#21046' AI '#33021#21542#20174#39033#30446#21024#38500#23545#35937#12289#20803#20214#12289#23553#35013#12289#32593#32476#12289#22270#32440#12289#35268#21017#12289#21464#20307#12289#23618#12289#25991#26723#25110#24067#32447#12290#20854#20182#32534#36753#25805#20316#20173#21487#25191#34892#12290
    Else If Text = 'Whether the AI may close a document or a project.' Then Result := #25511#21046' AI '#33021#21542#20851#38381#25991#26723#25110#39033#30446#12290
    Else If Text = 'Whether the AI may pick menus, press dialog buttons and type into Altium. EDA_AGENT_UI_AUTOMATION=0 in the AI client''s config also turns it off, whatever this says.' Then Result := #25511#21046' AI '#33021#21542#25805#20316' Altium '#33756#21333#12289#23545#35805#26694#21644#38190#30424#36755#20837#12290'AI '#23458#25143#31471#37197#32622#20013#30340' EDA_AGENT_UI_AUTOMATION=0 '#20063#20250#31105#29992#27492#21151#33021#12290
    Else If Text = 'Fit the board outline, with a margin, or the sheet in the window after each edit the AI makes. Parts parked off the board do not zoom the view out. EDA_AGENT_KEEP_BOARD_IN_VIEW=1 in the AI client''s config also turns it on.' Then Result := 'AI '#27599#27425#32534#36753#21518#23558#26495#26694#25110#22270#32440#36866#37197#33267#31383#21475#65292#26495#26694#30041#26377#36793#36317#12290#26495#22806#26242#25918#20803#20214#19981#20250#20351#35270#22270#32553#23567#12290'AI '#23458#25143#31471#20063#21487#29992' EDA_AGENT_KEEP_BOARD_IN_VIEW=1 '#21551#29992#27492#21151#33021#12290
    Else If Text = 'The unit the AI gives and reads lengths in: coordinates, widths, clearances, thicknesses. Each AI session starts in this unit and may change its own; every reply says which unit it is in.' Then Result := 'AI '#35835#21462#21644#25351#23450#22352#26631#12289#23485#24230#12289#38388#36317#21450#21402#24230#26102#20351#29992#30340#40664#35748#21333#20301#12290#21508#20250#35805#21487#33258#34892#35843#25972#65292#22238#22797#20250#27880#26126#20351#29992#30340#21333#20301#12290
    Else If Text = 'What happens to a dialog a tool opens, such as the Engineering Change Order or the Teardrops options. Automatic: the AI answers it as the tool was asked, then reads the result back. Manual: the dialog waits for you.' Then Result := #22788#29702#24037#20855#25171#24320#30340#23545#35805#26694#65292#20363#22914#24037#31243#21464#26356#25351#20196#21644#27882#28404#36873#39033#12290#33258#21160#27169#24335#25353#35831#27714#20316#31572#24182#35835#22238#32467#26524#65292#25163#21160#27169#24335#31561#24453#20320#25805#20316#12290
    Else If Text = 'Count the tokens each AI tool call costs, as an estimate from the size of its text and pictures. The totals show on the dashboard''s Tools panel and with eda-agent usage. Nothing is added to what the AI reads.' Then Result := #26681#25454#25991#26412#21644#22270#29255#22823#23567#20272#31639#27599#27425#35843#29992#30340' Token '#29992#37327#12290#24635#37327#21487#22312#20202#34920#26495#24037#20855#38754#26495#25110' eda-agent usage '#20013#26597#30475#12290
    Else If Text = 'How strictly the router holds the AI to routing discipline. Enforced: a critical net (pair, clock, switching node, antenna feed) needs a sourced routing brief first, and a round is written only once the AI has answered every finding. Advisory: findings are reported but nothing waits. Off: neither. The rules the AI gives are obeyed at every level, and your own routing is never blocked.' Then Result := #25511#21046' AI '#24067#32447#26102#25191#34892#24067#32447#35268#33539#30340#20005#26684#31243#24230#12290#24378#21046#27169#24335#35201#27714#20808#20026#20851#38190#32593#32476#25552#20379#26377#26469#28304#30340#24067#32447#26041#26696#65292#24182#22312#27599#36718#20889#20837#21069#22788#29702#20840#37096#21457#29616#12290#25552#31034#27169#24335#21482#25253#21578#21457#29616#12290#20851#38381#21518#20572#29992#19978#36848#27969#31243#12290#21508#27169#24335#20173#25191#34892' AI '#25351#23450#30340#35268#21017#65292#20320#33258#24049#30340#24067#32447#19981#21463#38480#21046#12290
    Else If Text = 'Whether the AI may start Altium''s own autorouter. Not allowed: the AI routes with the EDA Agent router, which follows its routing brief and stops for review after each round. Allowed: the AI may start Altium''s autorouter when you ask for it; the AI cannot work or stop it until it ends. Your own use of it is never blocked.' Then Result := #25511#21046' AI '#33021#21542#21551#21160' Altium '#33258#24102#30340#33258#21160#24067#32447#22120#12290#31105#27490#26102#20351#29992' EDA Agent '#24067#32447#22120#65292#25353#26041#26696#25191#34892#24182#22312#27599#36718#21518#31561#24453#23457#26597#12290#20801#35768#26102#21487#24212#35831#27714#21551#21160' Altium '#24067#32447#22120#65292#36816#34892#32467#26463#21069' AI '#26080#27861#25805#20316#25110#20572#27490#23427#12290#20320#20173#21487#33258#34892#20351#29992#23427#12290
    Else If Text = 'Whether a footprint may keep a basic 3D model: extruded boxes, cylinders or spheres instead of a STEP model of the part. Not allowed: the AI reports each footprint that has one, asks you whether to replace it, and builds the replacement from the datasheet drawing.' Then Result := #25511#21046#23553#35013#33021#21542#20197#25289#20280#26041#20307#12289#22278#26609#25110#29699#20307#20316#20026#22522#30784' 3D '#27169#22411#12290#31105#27490#26102#65292'AI '#20250#25253#21578#36825#20123#23553#35013#65292#24449#27714#26367#25442#24847#35265#21518#25353#25968#25454#25163#20876#22270#32440#24314#31435' STEP '#27169#22411#12290
    Else If Text = 'Open the help page in your browser: labelled pictures of each part of this window, then every setting on the Config tab explained.' Then Result := #22312#27983#35272#22120#25171#24320#24110#21161#39029#38754#65292#26597#30475#31383#21475#21508#37096#20998#30340#22270#35299#21644#35774#32622#39029#35828#26126#12290
    Else If Text = 'A newer eda-agent is out. Ask your AI assistant to update it; it tells you what is new first.' Then Result := #26377#26032#29256' eda-agent '#21487#29992#12290#35831#35753' AI '#21161#25163#26816#26597#26356#26032#20869#23481#24182#26356#26032#12290
    Else If Text = 'RKM code of IEC 60062, the letter in place of the decimal point: 4K7, 2u2, 100n, 3V3, 0R1.' Then Result := #25353' IEC 60062 '#20351#29992#23383#27597#20195#26367#23567#25968#28857#65292#20363#22914' 4K7'#12289'2u2'#12289'100n'#12289'3V3'#12289'0R1'#12290
    Else If Text = 'A decimal point and an SI prefix, with the unit: 4.7k, 2.2uF, 100nF, 10uH, 3.3V. Resistors carry no unit.' Then Result := #20351#29992#23567#25968#28857#12289'SI '#35789#22836#21644#21333#20301#65292#20363#22914' 4.7k'#12289'2.2uF'#12289'100nF'#12289'10uH'#12289'3.3V'#12290#30005#38459#20540#30465#30053#21333#20301#12290
    Else If Text = 'A decimal point and an SI prefix: 4.7k, 2.2u, 100n, 3.3V, 0.1.' Then Result := #20351#29992#23567#25968#28857#21644' SI '#35789#22836#65292#20363#22914' 4.7k'#12289'2.2u'#12289'100n'#12289'3.3V'#12289'0.1'#12290
    Else If Text = 'Values are left as they are written. Nothing is reformatted.' Then Result := #20445#30041#20803#20214#20540#30340#21407#26377#20889#27861#12290
    Else If Text = '. Those run without the check, and each result says it was skipped.' Then Result := #12290#36825#20123#25805#20316#19981#32463#26816#26597#30452#25509#36816#34892#65292#27599#20010#32467#26524#37117#20250#27880#26126#26816#26597#24050#36339#36807#12290
    Else If Text = ', ' Then Result := #12289
    Else If Text = 'footprints vs drawing' Then Result := #23553#35013#19982#25968#25454#25163#20876#22270
    Else If Text = 'symbols vs pin table' Then Result := #31526#21495#19982#24341#33050#34920
    Else If Text = 'pins vs pads' Then Result := #24341#33050#19982#28938#30424
    Else If Text = '3D bodies vs drawing' Then Result := '3D '#27169#22411#19982#25968#25454#25163#20876#22270
    Else If Text = 'SPICE model files' Then Result := 'SPICE '#27169#22411#25991#20214
    Else If Text = 'fab exports' Then Result := #29983#20135#25991#20214#23548#20986
    Else If Text = 'Every check runs before a part is built or fab files are written.' Then Result := #29983#25104#20803#20214#25110#20889#20837#29983#20135#25991#20214#21069#25191#34892#20840#37096#26816#26597#12290
    Else If Text = 'Off: ' Then Result := #24050#31105#29992#65306
    Else If Text = 'Read-only: every command that changes a design is refused. Reads, checks and exports still run.' Then Result := #21482#35835#27169#24335#25298#32477#20462#25913#35774#35745#30340#21629#20196#12290#35835#21462#12289#26816#26597#21644#23548#20986#20173#21487#25191#34892#12290
    Else If Text = 'The AI may change the open designs.' Then Result := 'AI '#21487#20197#20462#25913#24050#25171#24320#30340#35774#35745#12290
    Else If Text = 'Refused: nothing is deleted or removed. Other edits still run.' Then Result := #31105#27490#21024#38500#25110#31227#38500#23545#35937#12290#20854#20182#32534#36753#20173#21487#25191#34892#12290
    Else If Text = 'The AI may delete objects, parts, nets, rules and the like.' Then Result := 'AI '#21487#20197#21024#38500#23545#35937#12289#20803#20214#12289#32593#32476#21644#35268#21017#31561#12290
    Else If Text = 'Refused: the AI cannot close a document or a project.' Then Result := #31105#27490' AI '#20851#38381#25991#26723#25110#39033#30446#12290
    Else If Text = 'The AI may close documents and projects.' Then Result := 'AI '#21487#20197#20851#38381#25991#26723#21644#39033#30446#12290
    Else If Text = 'Off: the AI cannot pick menus, press dialog buttons or type. Some tasks have no other route.' Then Result := #31105#27490' AI '#25805#20316#33756#21333#12289#23545#35805#26694#25110#38190#30424#36755#20837#12290#37096#20998#20219#21153#38656#35201#36825#20123#25805#20316#12290
    Else If Text = 'The AI may pick menus, press dialog buttons and type where there is no API route.' Then Result := #27809#26377' API '#21487#29992#26102#65292'AI '#21487#20197#25805#20316#33756#21333#12289#23545#35805#26694#24182#36755#20837#25991#26412#12290
    Else If Text = 'After each edit the window is fitted to the board outline or the sheet, at most every 2 seconds.' Then Result := #32534#36753#21518#23558#26495#26694#25110#22270#32440#36866#37197#33267#31383#21475#65292#26368#22810#27599#20004#31186#35843#25972#19968#27425#12290
    Else If Text = 'New AI sessions give and read lengths in millimetres.' Then Result := #26032' AI '#20250#35805#25353#27627#31859#35835#21462#21644#25351#23450#38271#24230#12290
    Else If Text = 'New AI sessions give and read lengths in mils.' Then Result := #26032' AI '#20250#35805#25353' mil '#35835#21462#21644#25351#23450#38271#24230#12290
    Else If Text = 'A dialog a tool opens waits for you to answer it.' Then Result := #24037#20855#25171#24320#30340#23545#35805#26694#20250#31561#24453#20320#25805#20316#12290
    Else If Text = 'The AI answers the dialogs its tools open: change orders, teardrops.' Then Result := 'AI '#33258#21160#22788#29702#24037#20855#25171#24320#30340#23545#35805#26694#65292#20363#22914#24037#31243#21464#26356#21644#27882#28404#35774#32622#12290
    Else If Text = 'Each tool call''s token cost is counted, for the dashboard and eda-agent usage.' Then Result := #32479#35745#27599#27425#24037#20855#35843#29992#30340' Token '#29992#37327#65292#21487#22312#20202#34920#26495#25110#36890#36807' eda-agent usage '#21629#20196#26597#30475#12290
    Else If Text = 'No brief is asked for and nothing waits on findings. The AI''s rules are still obeyed.' Then Result := #26080#38656#24067#32447#26041#26696#65292#20063#26080#38656#31561#24453#21457#29616#39033#22788#29702#23436#27605#12290#20173#25191#34892' AI '#25351#23450#30340#35268#21017#12290
    Else If Text = 'Findings are reported; nothing waits for the AI to answer them.' Then Result := #25253#21578#21457#29616#39033#65292#24067#32447#27969#31243#32487#32493#25191#34892#12290
    Else If Text = 'Critical nets need a sourced brief; each finding is answered before a round is written.' Then Result := #20851#38190#32593#32476#38656#25552#20379#26377#20381#25454#30340#24067#32447#26041#26696#65292#27599#36718#20889#20837#21069#39035#36880#39033#22238#24212#26816#26597#21457#29616#30340#38382#39064#12290
    Else If Text = 'The AI may start Altium''s autorouter when you ask for it.' Then Result := 'AI '#21487#24212#35831#27714#21551#21160' Altium '#33258#21160#24067#32447#22120#12290
    Else If Text = 'The AI routes with the EDA Agent router and cannot start Altium''s autorouter.' Then Result := 'AI '#20351#29992' EDA Agent '#24067#32447#22120#65292#31105#27490#21551#21160' Altium '#33258#21160#24067#32447#22120#12290
    Else If Text = 'A footprint may keep extruded boxes, cylinders or spheres as its 3D model.' Then Result := #23553#35013#21487#20197#20351#29992#25289#20280#26041#20307#12289#22278#26609#25110#29699#20307#20316#20026' 3D '#27169#22411#12290
    Else If Text = 'Footprints with only extruded boxes, cylinders or spheres are reported, and you are asked before each is replaced with a STEP model from its drawing.' Then Result := #26816#20986#20165#20351#29992#38271#26041#20307#12289#22278#26609#20307#25110#29699#20307#20316#20026' 3D '#27169#22411#30340#23553#35013#12290#26681#25454#22270#32440#36880#20010#26367#25442#20026' STEP '#27169#22411#21069#65292#23558#24449#27714#20320#30340#30830#35748#12290
    Else If Text = 'Read-only' Then Result := #21482#35835
    Else If Text = 'Refused' Then Result := #31105#27490
    Else If Text = 'On' Then Result := #21551#29992
    Else If Text = 'Off' Then Result := #20851#38381
    Else If Text = 'always on' Then Result := #22987#32456#36816#34892;
End;
{ The notice line under the figures takes no room until there is something }
{ to say: the last error, or why Dashboard did nothing.                     }
Procedure ShowNotice(Text : String);
Begin
    LastNoticeText := Text;
    Try lbl_LastErr.Caption := UiText(Text); Except End;
    Try
        If Text = '' Then pnl_ErrBar.Height := 0
        Else pnl_ErrBar.Height := 16;
    Except End;
End;


Function PadLeft(S : String; Width : Integer) : String;
Begin
    Result := S;
    While Length(Result) < Width Do Result := ' ' + Result;
End;

Function PadRight(S : String; Width : Integer) : String;
Begin
    Result := S;
    While Length(Result) < Width Do Result := Result + ' ';
End;


Procedure EnsureStatusBuffers(Dummy : Integer);
Begin
    If PerfNames     = Nil Then PerfNames     := TStringList.Create;
    If PerfCountStrs = Nil Then PerfCountStrs := TStringList.Create;
    If PerfTotalStrs = Nil Then PerfTotalStrs := TStringList.Create;
    If PerfMaxStrs   = Nil Then PerfMaxStrs   := TStringList.Create;
End;


{ Spinner glyph cycle. Classic terminal-spinner ASCII for max compatibility   }
{ with DelphiScript's TMemo / TLabel rendering, which doesn't reliably show   }
{ 3-byte UTF-8 sequences without a font fallback.                             }
Function SpinnerGlyph(Frame : Integer) : String;
Begin
    Case (Frame Mod SPINNER_FRAMES) Of
        0: Result := '|';
        1: Result := '/';
        2: Result := '-';
    Else
        Result := '\';
    End;
End;


Function ShouldShowLine(LogLine : String) : Boolean;
Var
    UpperLine, UpperFilt : String;
Begin
    Result := True;
    If HidePingsFlag And (Pos('application.ping', LogLine) > 0) Then
    Begin
        Result := False;
        Exit;
    End;
    If FilterText <> '' Then
    Begin
        UpperLine := UpperCase(LogLine);
        UpperFilt := UpperCase(FilterText);
        If Pos(UpperFilt, UpperLine) = 0 Then
        Begin
            Result := False;
            Exit;
        End;
    End;
End;


{ Used to re-render mmo_Log from a TStringList buffer when filter flags     }
{ changed. The buffer was a DelphiScript minefield, so we dropped it; this   }
{ procedure now just clears the visible memo. Callers that previously       }
{ wanted "apply new filter to old entries" now just see a clean slate after }
{ toggling filter chips, which is honest and side-steps the buggy API.      }
Procedure RebuildVisibleLog(Dummy : Integer);
Begin
    Try
        mmo_Log.Lines.BeginUpdate;
        Try
            mmo_Log.Lines.Clear;
        Finally
            mmo_Log.Lines.EndUpdate;
        End;
    Except End;
End;


{ Perf-table helpers. Lists are parallel: PerfNames[i] <-> the i-th         }
{ count/total/max stringified ints. Names are case-sensitive command IDs.    }
Function FindOrAddPerf(Command : String) : Integer;
Begin
    EnsureStatusBuffers(0);
    Result := PerfNames.IndexOf(Command);
    If Result >= 0 Then Exit;
    PerfNames.Add(Command);
    PerfCountStrs.Add('0');
    PerfTotalStrs.Add('0');
    PerfMaxStrs.Add('0');
    Result := PerfNames.Count - 1;
End;

Procedure ResetPerfStats(Dummy : Integer);
Begin
    { DelphiScript on this build refuses to resolve .Free or .Count on  }
    { module-level TStringList from inside this Procedure - even when    }
    { proxied through a clearly-typed local Tmp. Both methods work fine  }
    { in other .pas files in the same project. The pattern that DOES     }
    { compile here: reassign new TStringLists, let the GC collect the    }
    { old ones (Pascal's reference-counted Interface model OR a one-     }
    { time leak per session of ~4 small TStringLists is acceptable for   }
    { a dashboard reset action).                                          }
    PerfNames     := TStringList.Create;
    PerfCountStrs := TStringList.Create;
    PerfTotalStrs := TStringList.Create;
    PerfMaxStrs   := TStringList.Create;
End;

{ Width of a text in the Perf memo, in half columns of its Consolas font. A }
{ Chinese character drawn there by font fallback is about one and a half    }
{ columns wide.                                                             }
Function HalfColumns(S : String) : Integer;
Var
    I : Integer;
Begin
    Result := 0;
    For I := 1 To Length(S) Do
        If Copy(S, I, 1) >= #11904 Then Result := Result + 3
        Else Result := Result + 2;
End;

{ Spaces until the text ends as near the half column End2 as spaces allow. }
Function PadToHalfColumn(S : String; End2 : Integer) : String;
Begin
    Result := S;
    While HalfColumns(Result) + 1 < End2 Do Result := Result + ' ';
End;

{ The header's columns end where the rows' columns end: 30, 36, 46, 56. }
Function PerfHeader(Dummy : Integer) : String;
Var
    Line : String;
Begin
    Line := PadToHalfColumn(UiText('command'), 60);
    Line := PadToHalfColumn(Line, 72 - HalfColumns(UiText('N'))) + UiText('N');
    Line := PadToHalfColumn(Line, 92 - HalfColumns(UiText('avg ms'))) + UiText('avg ms');
    Result := PadToHalfColumn(Line, 112 - HalfColumns(UiText('max ms'))) + UiText('max ms');
End;

Procedure EnsurePerfHeader(Dummy : Integer);
Begin
    Try
        If mmo_Perf.Lines.Count < 2 Then
        Begin
            mmo_Perf.Lines.BeginUpdate;
            Try
                mmo_Perf.Lines.Clear;
                mmo_Perf.Lines.Add(PerfHeader(0));
                mmo_Perf.Lines.Add(StringOfChar('-', 56));
            Finally
                mmo_Perf.Lines.EndUpdate;
            End;
        End;
    Except End;
End;

Function FormatPerfLine(Idx : Integer) : String;
Var
    CountVal, TotalVal, MaxVal, AvgVal : Integer;
Begin
    CountVal := StrToIntDef(PerfCountStrs[Idx], 0);
    TotalVal := StrToIntDef(PerfTotalStrs[Idx], 0);
    MaxVal   := StrToIntDef(PerfMaxStrs[Idx], 0);
    If CountVal = 0 Then AvgVal := 0
    Else AvgVal := TotalVal Div CountVal;
    Result := PadRight(PerfNames[Idx], 30)
            + PadLeft(IntToStr(CountVal), 6)
            + PadLeft(IntToStr(AvgVal), 10)
            + PadLeft(IntToStr(MaxVal), 10);
End;

Procedure TrackPerf(Command : String; DurationMs : Cardinal);
Var
    Idx, CountVal, TotalVal, MaxVal, Dms, RowLineIdx : Integer;
    Line : String;
    IsNew : Boolean;
Begin
    IsNew := (PerfNames.IndexOf(Command) < 0);
    Idx := FindOrAddPerf(Command);
    If Idx < 0 Then Exit;
    { Promote DurationMs (Cardinal) to a plain Integer local. DelphiScript }
    { rejects both Cardinal() and Integer() typecasts, so we lean on        }
    { implicit conversion via assignment to a typed local instead.          }
    Dms      := DurationMs;
    CountVal := StrToIntDef(PerfCountStrs[Idx], 0) + 1;
    TotalVal := StrToIntDef(PerfTotalStrs[Idx], 0) + Dms;
    MaxVal   := StrToIntDef(PerfMaxStrs[Idx], 0);
    If Dms > MaxVal Then MaxVal := Dms;
    PerfCountStrs[Idx] := IntToStr(CountVal);
    PerfTotalStrs[Idx] := IntToStr(TotalVal);
    PerfMaxStrs[Idx]   := IntToStr(MaxVal);

    { Incremental write into mmo_Perf. The previous implementation did a    }
    { full Clear+repopulate after every command, which DelphiScript's       }
    { TMemo flickers visibly (BeginUpdate doesn't fully suppress the        }
    { paint between the Clear and the re-add). Replacing the single       }
    { changed row in place keeps the panel rock-stable and removes the     }
    { "UI blanks out then reappears" the user reported.                    }
    EnsurePerfHeader(0);
    Line := FormatPerfLine(Idx);
    RowLineIdx := 2 + Idx;   { 2 header lines come first }
    Try
        If IsNew Or (RowLineIdx >= mmo_Perf.Lines.Count) Then
            mmo_Perf.Lines.Add(Line)
        Else
            mmo_Perf.Lines[RowLineIdx] := Line;
    Except End;
End;


{ Full rebuild kept for the "Reset perf" button and the tab-switch case   }
{ where the memo might have been blanked while hidden. Hot path now uses  }
{ TrackPerf's incremental update.                                          }
Procedure RefreshPerfPanel(Dummy : Integer);
Var
    I : Integer;
Begin
    EnsureStatusBuffers(0);
    If PerfNames.Count = 0 Then Exit;
    Try
        mmo_Perf.Lines.BeginUpdate;
        Try
            mmo_Perf.Lines.Clear;
            mmo_Perf.Lines.Add(PerfHeader(0));
            mmo_Perf.Lines.Add(StringOfChar('-', 56));
            For I := 0 To PerfNames.Count - 1 Do
                mmo_Perf.Lines.Add(FormatPerfLine(I));
        Finally
            mmo_Perf.Lines.EndUpdate;
        End;
    Except End;
End;


{ Visible severity tag for a log row. ERR has the loudest visual weight.   }
{ Public entry point called from Dispatcher.ProcessSingleRequest after every }
{ command. RequestId is the 32-char hex; we show first 8 in the log so the   }
{ user can grep bridge_trace.log for the exact call.                         }
Procedure AppendLogLine(Command : String; DurationMs : Cardinal; IsError : Boolean;
                        RequestId : String; ErrorDetail : String);
Var
    Line, IdShort : String;
Begin
    EnsureStatusBuffers(0);
    TrackPerf(Command, DurationMs);

    { "Only slow" hides fast (<100 ms) non-error calls. Done here against the }
    { raw duration/error rather than by string-searching a tag prefix.        }
    If OnlySlowFlag And (Not IsError) And (DurationMs < 100) Then Exit;

    IdShort := Copy(RequestId, 1, 8);
    If IdShort = '' Then IdShort := '--------';

    Line := PadLeft(IntToStr(DurationMs), 5) + ' ms  '
          + IdShort + '  ' + Command;

    { Apply the filter at write time. The committed pattern wrote straight  }
    { to mmo_Log.Lines via TStrings (TMemo property), which DelphiScript    }
    { routes through fine. Skipping an entry just means the user doesn't    }
    { see it until a future entry matches the new filter.                   }
    If Not ShouldShowLine(Line) Then Exit;
    Try
        mmo_Log.Lines.Insert(0, Line);
        If IsError And (ErrorDetail <> '') Then
            mmo_Log.Lines.Insert(1, '      `-- ' + ErrorDetail);
        While mmo_Log.Lines.Count > MAX_LOG_LINES Do
            mmo_Log.Lines.Delete(mmo_Log.Lines.Count - 1);
    Except End;

    If IsError Then
    Begin
        Try
            If ErrorDetail <> '' Then
                ShowNotice('! ' + Command + ': ' + ErrorDetail)
            Else
                ShowNotice('! last error: ' + Command);
        Except End;
    End;
End;


{ Dispatcher calls this just before invoking ProcessCommand so the spinner   }
{ kicks on. ResetInFlight clears it after the call returns.                  }
Procedure SetInFlight(Command : String);
Begin
    Try
        InFlightCommand := Command;
        InFlightStartMs := GetTickCount;
        InFlightActive := True;
        SpinnerFrame := 0;
        Try tmr_Spinner.Enabled := True; Except End;
        Try
            pnl_StatusDot.Color := COLOR_ACCENT_AMBER;
            lbl_Spinner.Caption := SpinnerGlyph(SpinnerFrame);
            lbl_Status.Caption := Command + '  (0.0 s)';
            lbl_Status.Font.Color := COLOR_TEXT_BODY;
        Except End;
    Except End;
End;

Procedure ResetInFlight(Dummy : Integer);
Begin
    Try
        InFlightActive := False;
        InFlightCommand := '';
        Try tmr_Spinner.Enabled := False; Except End;
        Try
            lbl_Spinner.Caption := '';
            If PausedFlag Then
            Begin
                pnl_StatusDot.Color := COLOR_TEXT_FAINT;
                lbl_Status.Caption := UiText('paused');
                lbl_Status.Font.Color := COLOR_TEXT_MUTED;
            End
            Else
            Begin
                pnl_StatusDot.Color := COLOR_ACCENT_GREEN;
                lbl_Status.Caption := UiText('idle');
                lbl_Status.Font.Color := COLOR_TEXT_BODY;
            End;
        Except End;
    Except End;
End;


{ Tooltips. Each button's icon is a label lying on top of it, so the label }
{ carries the same hint, or hovering the icon would show nothing. The      }
{ delay before a hint appears is Altium's own, the same as its toolbars.  }
{ Altium's hint window does not wrap, so a long hint is broken into lines }
{ here at the first space after 50 characters.                            }
Function WrapTip(Text : String) : String;
Var
    I, LineLen : Integer;
    C, Wrapped : String;
Begin
    Wrapped := '';
    LineLen := 0;
    For I := 1 To Length(Text) Do
    Begin
        C := Copy(Text, I, 1);
        If (C = ' ') And (LineLen >= 50) Then
        Begin
            Wrapped := Wrapped + #13#10;
            LineLen := 0;
        End
        Else
        Begin
            Wrapped := Wrapped + C;
            LineLen := LineLen + 1;
        End;
    End;
    Result := Wrapped;
End;

Procedure SetTip(Ctl : TControl; Text : String);
Begin
    Try
        Ctl.Hint := WrapTip(UiText(Text));
        Ctl.ShowHint := True;
    Except End;
End;

Const
    TIP_OPENWEB_ON = 'Open the web dashboard in your browser: design review, '
        + 'components, nets, libraries and the plan for the open project.';
    TIP_OPENWEB_OFF = 'The web dashboard is not running. Start it with the '
        + 'command at the bottom of this window, then this button opens it.';
    TIP_PAUSE = 'Stop handling commands from the AI. New requests wait until '
        + 'you resume (the AI may give up on them if the pause is long), and '
        + 'the bridge does not switch itself off while paused.';
    TIP_RESUME = 'Start handling commands from the AI again.';
    TIP_SAVING_ON = 'Saving is allowed: the bridge saves documents when a '
        + 'command asks it to. Click to turn saving off, so edits stay '
        + 'unsaved in Altium until you save them yourself. Kept across restarts.';
    TIP_SAVING_OFF = 'Saving is off: the bridge refuses every save, and its '
        + 'edits stay unsaved in Altium until you save them yourself. Click '
        + 'to allow saving again. Kept across restarts.';

Procedure ApplyTips(Dummy : Integer);
Var
    Tip : String;
Begin
    Tip := 'What the bridge is doing now. Green: idle and ready. Amber: '
        + 'running a command, shown with its name and elapsed time. '
        + 'Grey: paused.';
    SetTip(pnl_StatusDot, Tip);  SetTip(lbl_Status, Tip);
    SetTip(lbl_Spinner, Tip);
    SetTip(lbl_Version, 'Version of the eda-agent scripts loaded in Altium.');

    Tip := 'How long this bridge session has been running in Altium.';
    SetTip(pnl_K1, Tip);  SetTip(lbl_LblUp, Tip);  SetTip(lbl_ValUp, Tip);
    Tip := 'Commands handled in this session, keep-alive pings included.';
    SetTip(pnl_K2, Tip);  SetTip(lbl_LblReq, Tip);  SetTip(lbl_ValReq, Tip);
    Tip := 'Total time Altium has spent running commands in this session. '
        + 'The rest of the time it is free for you to work.';
    SetTip(pnl_K3, Tip);  SetTip(lbl_LblMs, Tip);  SetTip(lbl_ValMs, Tip);
    Tip := 'Time left before the bridge stops on its own when no commands '
        + 'arrive. Every command starts the countdown again, and so does '
        + 'Renew. Amber under two minutes, red under 30 seconds; it does not '
        + 'run while paused. Double-click to switch auto-off off ("always on") '
        + 'or back on for this session; the config file is not changed.';
    SetTip(pnl_K4, Tip);  SetTip(lbl_LblStop, Tip);  SetTip(lbl_ValStop, Tip);

    Tip := 'The latest error or notice from the bridge.';
    SetTip(pnl_ErrBar, Tip);  SetTip(lbl_LastErr, Tip);

    SetTip(btn_OpenWeb, TIP_OPENWEB_OFF);  SetTip(ico_OpenWeb, TIP_OPENWEB_OFF);
    SetTip(btn_Pause, TIP_PAUSE);  SetTip(ico_Pause, TIP_PAUSE);
    SetTip(ico_Resume, TIP_RESUME);
    Tip := 'Start the auto-off countdown again, so the bridge stays '
        + 'connected for another full period.';
    SetTip(btn_Renew, Tip);  SetTip(ico_Renew, Tip);
    Tip := 'Empty the command log below. Altium, the Perf tab and the '
        + 'session totals are not affected.';
    SetTip(btn_ClearLog, Tip);  SetTip(ico_ClearLog, Tip);
    SetTip(btn_Saving, TIP_SAVING_ON);  SetTip(ico_Saving, TIP_SAVING_ON);
    Tip := 'Disconnect the AI from Altium: the bridge stops and this window '
        + 'closes. Nothing is saved, so unsaved edits stay open in Altium.';
    SetTip(btn_Detach, Tip);  SetTip(ico_Detach, Tip);

    Tip := 'Show only new log lines that contain this text (any case). '
        + 'Changing it clears the log.';
    SetTip(ico_Filter, Tip);  SetTip(edt_Filter, Tip);
    SetTip(chk_HidePings, 'Leave out the keep-alive pings the AI client '
        + 'sends every 30 seconds, so the log shows real work. Changing it '
        + 'clears the log.');
    SetTip(chk_OnlySlow, 'Show only commands that took 100 ms or more, '
        + 'and every error. Changing it clears the log.');
    SetTip(chk_OnTop, 'Keep this window in front of Altium''s other windows.');

    SetTip(tab_Log, 'Commands as they run, newest at the top: time taken '
        + 'in ms, request id and command.');
    SetTip(tab_Perf, 'Totals per command for this session: how many times '
        + 'it ran, and its average and longest time in ms.');
    SetTip(tab_Config, 'Your choices for how the bridge works. Kept across '
        + 'restarts.');
    Tip := 'How a component value is written when it is cleaned up. '
        + 'Kept across restarts.';
    SetTip(lbl_CfgValue, Tip);
    SetTip(opt_FmtNone, 'Leave every value as it is written.');
    SetTip(opt_FmtRkm, 'RKM code of IEC 60062: the letter in place of the '
        + 'decimal point, so a lost point cannot change the value. No unit.');
    SetTip(opt_FmtSi, 'A decimal point and an SI prefix, without the unit.');
    SetTip(opt_FmtSiUnit, 'A decimal point and an SI prefix, with the unit '
        + 'symbol. Resistors carry no unit, since the ohm sign cannot pass '
        + 'through the bridge.');
    Tip := 'Whether the AI may change designs. Read-only refuses every '
        + 'command that is not a read. EDA_AGENT_READONLY in the AI client''s '
        + 'config also makes it read-only, whatever this says.';
    SetTip(lbl_CfgEdits, Tip);  SetTip(opt_EditsAllowed, Tip);
    SetTip(opt_EditsReadOnly, Tip);
    Tip := 'Whether the AI may delete or remove anything: objects, parts, '
        + 'footprints, nets, sheets, rules, variants, layers, documents from a '
        + 'project, routing. Other edits still run.';
    SetTip(lbl_CfgDelete, Tip);  SetTip(opt_DeleteAllowed, Tip);
    SetTip(opt_DeleteRefused, Tip);
    Tip := 'Whether the AI may close a document or a project.';
    SetTip(lbl_CfgClose, Tip);  SetTip(opt_CloseAllowed, Tip);
    SetTip(opt_CloseRefused, Tip);
    Tip := 'Whether the AI may pick menus, press dialog buttons and type into '
        + 'Altium. EDA_AGENT_UI_AUTOMATION=0 in the AI client''s config also '
        + 'turns it off, whatever this says.';
    SetTip(lbl_CfgAuto, Tip);  SetTip(opt_AutoOn, Tip);  SetTip(opt_AutoOff, Tip);
    Tip := 'Fit the board outline, with a margin, or the sheet in the window '
        + 'after each edit the AI makes. Parts parked off the board do not '
        + 'zoom the view out. EDA_AGENT_KEEP_BOARD_IN_VIEW=1 '
        + 'in the AI client''s config also turns it on.';
    SetTip(lbl_CfgView, Tip);  SetTip(opt_ViewOff, Tip);  SetTip(opt_ViewOn, Tip);
    Tip := 'The unit the AI gives and reads lengths in: coordinates, widths, '
        + 'clearances, thicknesses. Each AI session starts in this unit and '
        + 'may change its own; every reply says which unit it is in.';
    SetTip(lbl_CfgUnits, Tip);  SetTip(opt_UnitsMil, Tip);  SetTip(opt_UnitsMm, Tip);
    Tip := 'What happens to a dialog a tool opens, such as the Engineering '
        + 'Change Order or the Teardrops options. Automatic: the AI answers '
        + 'it as the tool was asked, then reads the result back. Manual: the '
        + 'dialog waits for you.';
    SetTip(lbl_CfgEco, Tip);  SetTip(opt_EcoAuto, Tip);  SetTip(opt_EcoManual, Tip);
    Tip := 'Count the tokens each AI tool call costs, as an estimate from the '
        + 'size of its text and pictures. The totals show on the dashboard''s '
        + 'Tools panel and with eda-agent usage. Nothing is added to what the '
        + 'AI reads.';
    SetTip(lbl_CfgUsage, Tip);  SetTip(opt_UsageOff, Tip);  SetTip(opt_UsageOn, Tip);
    Tip := 'How strictly the router holds the AI to routing discipline. '
        + 'Enforced: a critical net (pair, clock, switching node, antenna '
        + 'feed) needs a sourced routing brief first, and a round is written '
        + 'only once the AI has answered every finding. Advisory: findings are '
        + 'reported but nothing waits. Off: neither. The rules the AI gives '
        + 'are obeyed at every level, and your own routing is never blocked.';
    SetTip(lbl_CfgRouting, Tip);  SetTip(opt_RouteEnforced, Tip);
    SetTip(opt_RouteAdvisory, Tip);  SetTip(opt_RouteOff, Tip);
    Tip := 'Whether the AI may start Altium''s own autorouter. Not allowed: '
        + 'the AI routes with the EDA Agent router, which follows its routing '
        + 'brief and stops for review after each round. Allowed: the AI may '
        + 'start Altium''s autorouter when you ask for it; the AI cannot work '
        + 'or stop it until it ends. Your own use of it is never blocked.';
    SetTip(lbl_CfgAutorouter, Tip);  SetTip(opt_AutorouterNotAllowed, Tip);
    SetTip(opt_AutorouterAllowed, Tip);
    Tip := 'Whether a footprint may keep a basic 3D model: extruded boxes, '
        + 'cylinders or spheres instead of a STEP model of the part. Not '
        + 'allowed: the AI reports each footprint that has one, asks you '
        + 'whether to replace it, and builds the replacement from the '
        + 'datasheet drawing.';
    SetTip(lbl_CfgBasic3d, Tip);  SetTip(opt_Basic3dNotAllowed, Tip);
    SetTip(opt_Basic3dAllowed, Tip);
    SetTip(btn_Help, 'Open the help page in your browser: labelled pictures '
        + 'of each part of this window, then every setting on the Config tab explained.');
    SetTip(btn_Update, 'A newer eda-agent is out. Ask your AI assistant to '
        + 'update it; it tells you what is new first.');
    SetTip(btn_Language, 'Window language. Click to cycle Follow Altium, Simplified Chinese and English.');
    SetTip(btn_Sponsor, 'Open github.com/sponsors/salitronic in your browser.');
    SetTip(btn_SponsorHeart, 'Sponsor eda-agent on GitHub.');
    SetTip(btn_CopyCmd, 'Copy startup command');
    SetTip(btn_SponsorClose, 'Close this note. It stays closed; the heart '
        + 'above the log keeps the link.');
End;


{ Open-Dashboard button reflects actual dashboard availability via a         }
{ heartbeat file the Python dashboard process writes every ~3s: a Unix      }
{ epoch timestamp in workspace/dashboard.heartbeat. If the timestamp is     }
{ within the last 15s the dashboard is up (could be the in-process one      }
{ MCP spawned OR a standalone `python -m eda_agent.server dashboard` run    }
{ -- both refresh the same file), button is active. Otherwise grey it out  }
{ and tell the user via caption that no dashboard is reachable.            }
{ Update badge: the MCP server writes update_available.flag to the        }
{ workspace when its update check finds a newer eda-agent, and removes it  }
{ once this copy is current. FileExists reads the directory entry only, so }
{ checking it on every refresh never meets a half-written file.            }
Procedure UpdateUpdateBadge(Dummy : Integer);
Var
    Show : Boolean;
Begin
    Show := False;
    Try Show := FileExists(WorkspaceDir + UPDATE_FLAG_FILE); Except End;
    Try
        If btn_Update.Visible <> Show Then btn_Update.Visible := Show;
    Except End;
End;

Procedure btn_UpdateClick(Sender : TObject);
Begin
    ShowNotice('a newer eda-agent is out: ask your AI assistant to update it');
End;

Procedure btn_UpdateEnter(Sender : TObject);
Begin Try btn_Update.Color := COLOR_BG_HOVER; Except End; End;

Procedure btn_UpdateLeave(Sender : TObject);
Begin Try btn_Update.Color := COLOR_BG_CARD; Except End; End;

Procedure UpdateOpenWebState(Dummy : Integer);
Var
    HeartbeatPath : String;
    HeartbeatStamp, ThresholdStamp : Integer;
    NewEnabled : Boolean;
Begin
    NewEnabled := False;
    Try
        HeartbeatPath := WorkspaceDir + 'dashboard.heartbeat';
        { Read the heartbeat's MODIFICATION TIME, not its content. The      }
        { dashboard rewrites this file every ~3s, so its file timestamp is  }
        { the last-seen time. Opening the file content (ReadFileContent)    }
        { trips a Windows sharing violation whenever the dashboard is       }
        { mid-write, and the script engine surfaces that as a modal that    }
        { stalls the loop. FileAge queries the directory entry instead of   }
        { locking the content, so it never raises here regardless of how    }
        { the dashboard writes. It returns a DOS date-time stamp (-1 if     }
        { missing); DOS stamps are chronologically ordered, so a plain >=   }
        { against the threshold stamp tests "updated within 15s".           }
        HeartbeatStamp := FileAge(HeartbeatPath);
        If HeartbeatStamp >= 0 Then
        Begin
            ThresholdStamp := DateTimeToFileDate(Now - (15.0 / 86400.0));
            If HeartbeatStamp >= ThresholdStamp Then
                NewEnabled := True;
        End;
    Except End;

    { Avoid pointless repaints on every tick. }
    If NewEnabled = OpenWebEnabled Then Exit;
    OpenWebEnabled := NewEnabled;

    Try
        If NewEnabled Then
        Begin
            btn_OpenWeb.Color := COLOR_BG_ELEVATED;
            btn_OpenWeb.Font.Color := COLOR_TEXT_BODY;
            Try ico_OpenWeb.Font.Color := COLOR_TEXT_BODY; Except End;
            btn_OpenWeb.Cursor := crHandPoint;
            SetTip(btn_OpenWeb, TIP_OPENWEB_ON);
            SetTip(ico_OpenWeb, TIP_OPENWEB_ON);
        End
        Else
        Begin
            btn_OpenWeb.Color := COLOR_BG_CARD;
            btn_OpenWeb.Font.Color := COLOR_TEXT_FAINT;
            Try ico_OpenWeb.Font.Color := COLOR_TEXT_FAINT; Except End;
            btn_OpenWeb.Cursor := crDefault;
            SetTip(btn_OpenWeb, TIP_OPENWEB_OFF);
            SetTip(ico_OpenWeb, TIP_OPENWEB_OFF);
        End;
    Except End;
End;


{ Color the IDLE TIMEOUT KPI according to remaining seconds.                }
Procedure ColorCountdown(IdleSecToShutdown : Integer);
Var
    Col : Cardinal;
    Caption : String;
Begin
    { 0 = no auto-off: the countdown would otherwise subtract the elapsed }
    { time from 0 and show a meaningless number.                          }
    If AutoShutdownMs = 0 Then
    Begin
        Try
            lbl_ValStop.Font.Color := COLOR_ACCENT_GREEN;
            lbl_ValStop.Caption := UiText('always on');
        Except End;
        Exit;
    End;
    If IdleSecToShutdown <= 30 Then Col := COLOR_ACCENT_RED
    Else If IdleSecToShutdown <= 120 Then Col := COLOR_ACCENT_AMBER
    Else Col := COLOR_ACCENT_GREEN;

    If IdleSecToShutdown >= 60 Then
        Caption := IntToStr(IdleSecToShutdown Div 60) + 'm'
            + PadLeft(IntToStr(IdleSecToShutdown Mod 60), 2) + 's'
    Else
        Caption := IntToStr(IdleSecToShutdown) + 's';

    Try
        lbl_ValStop.Font.Color := Col;
        lbl_ValStop.Caption := Caption;
    Except End;
End;


Procedure UpdateStatusHeader(StatusStr : String);
Begin
    Try
        If Not InFlightActive Then
        Begin
            lbl_Status.Caption := UiText(StatusStr);
            lbl_Status.Font.Color := COLOR_TEXT_BODY;
        End;
    Except End;
End;


Procedure UpdateStatsLine(UptimeSec, Requests : Integer; AltiumMs : Cardinal;
                          IdleSecToShutdown : Integer);
Var
    UpStr, MsStr : String;
Begin
    { Uptime: humanize past a minute. }
    If UptimeSec >= 3600 Then
        UpStr := IntToStr(UptimeSec Div 3600) + 'h'
            + IntToStr((UptimeSec Mod 3600) Div 60) + 'm'
    Else If UptimeSec >= 60 Then
        UpStr := IntToStr(UptimeSec Div 60) + 'm'
            + PadLeft(IntToStr(UptimeSec Mod 60), 2) + 's'
    Else
        UpStr := IntToStr(UptimeSec) + 's';

    { Busy time: humanize ms past 1s. }
    If AltiumMs >= 60000 Then
        MsStr := IntToStr(AltiumMs Div 60000) + 'm'
            + IntToStr((AltiumMs Mod 60000) Div 1000) + 's'
    Else If AltiumMs >= 1000 Then
        MsStr := IntToStr(AltiumMs Div 1000) + '.'
            + PadLeft(IntToStr((AltiumMs Mod 1000) Div 100), 1) + 's'
    Else
        MsStr := IntToStr(AltiumMs) + 'ms';

    Try lbl_ValUp.Caption  := UpStr; Except End;
    Try lbl_ValReq.Caption := IntToStr(Requests); Except End;
    Try lbl_ValMs.Caption  := MsStr; Except End;
    ColorCountdown(IdleSecToShutdown);
    UpdateOpenWebState(0);
    UpdateUpdateBadge(0);
End;


{ Spinner tick: advance the rotating glyph and update the elapsed-ms      }
{ readout on the status line. Runs only while InFlightActive is True.    }
Procedure tmr_SpinnerTimer(Sender : TObject);
Var
    ElapsedMs : Cardinal;
    Tenths : Cardinal;
Begin
    If Not InFlightActive Then Exit;
    SpinnerFrame := (SpinnerFrame + 1) Mod SPINNER_FRAMES;
    Try lbl_Spinner.Caption := SpinnerGlyph(SpinnerFrame); Except End;
    ElapsedMs := GetTickCount - InFlightStartMs;
    Tenths := ElapsedMs Div 100;
    Try
        lbl_Status.Caption := InFlightCommand + '  ('
            + IntToStr(Tenths Div 10) + '.' + IntToStr(Tenths Mod 10) + ' s)';
    Except End;
End;


Procedure ApplyAlwaysOnTop(Dummy : Integer);
Begin
    Try
        If AlwaysOnTopFlag Then StatusForm.FormStyle := fsStayOnTop
        Else StatusForm.FormStyle := fsNormal;
    Except End;
End;


Procedure SetCheckCaption(Pnl : TPanel; Checked : Boolean; LabelText : String);
Begin
    Try
        Pnl.Caption := UiText(LabelText);
        If Checked Then
        Begin
            Pnl.Color := COLOR_BG_ELEVATED;
            Pnl.Font.Color := COLOR_TEXT_BODY;
        End
        Else
        Begin
            Pnl.Color := COLOR_BG_BASE;
            Pnl.Font.Color := COLOR_TEXT_MUTED;
        End;
    Except End;
End;

Procedure LeaveToggle(Pnl : TPanel; Checked : Boolean);
Begin
    Try
        If Checked Then Pnl.Color := COLOR_BG_ELEVATED
        Else Pnl.Color := COLOR_BG_BASE;
    Except End;
End;


{ A themed TPanel left on ParentBackground paints its parent's colour and
  ignores its own Color. Started through -RScriptingSystem:RunScript, every
  panel here drew in the base colour: no blue Open Dashboard, no red
  Detach, no status dot. Each panel owns its background from here on. }
Procedure OwnPanelColours(Pnl : TPanel);
Begin
    Try Pnl.ParentBackground := False; Except End;
End;

Procedure OwnAllPanelColours(Dummy : Integer);
Begin
    OwnPanelColours(pnl_Header);    OwnPanelColours(pnl_StatusDot);
    OwnPanelColours(pnl_KPIs);      OwnPanelColours(pnl_K1);
    OwnPanelColours(pnl_K2);        OwnPanelColours(pnl_K3);
    OwnPanelColours(pnl_K4);        OwnPanelColours(pnl_ErrBar);
    OwnPanelColours(btn_OpenWeb);
    OwnPanelColours(pnl_Controls);  OwnPanelColours(btn_Pause);
    OwnPanelColours(btn_Renew);     OwnPanelColours(btn_ClearLog);
    OwnPanelColours(btn_Detach);    OwnPanelColours(chk_HidePings);
    OwnPanelColours(chk_OnlySlow);  OwnPanelColours(chk_OnTop);
    OwnPanelColours(pnl_TabBar);    OwnPanelColours(tab_Log);
    OwnPanelColours(tab_Perf);      OwnPanelColours(pnl_Footer);
    OwnPanelColours(btn_CopyCmd);   OwnPanelColours(btn_Saving);
    OwnPanelColours(btn_CopyLog);   OwnPanelColours(tab_Config);
    OwnPanelColours(pnl_Sponsor);   OwnPanelColours(pnl_SponsorEdge);
    OwnPanelColours(btn_Sponsor);   OwnPanelColours(btn_SponsorClose);
    OwnPanelColours(btn_SponsorHeart); OwnPanelColours(btn_Update);
    OwnPanelColours(btn_Help);
    OwnPanelColours(pnl_Config);    OwnPanelColours(opt_FmtNone);
    OwnPanelColours(opt_FmtRkm);    OwnPanelColours(opt_FmtSi);
    OwnPanelColours(opt_FmtSiUnit);
    OwnPanelColours(opt_EditsAllowed); OwnPanelColours(opt_EditsReadOnly);
    OwnPanelColours(opt_AutoOn);    OwnPanelColours(opt_AutoOff);
    OwnPanelColours(opt_ViewOff);   OwnPanelColours(opt_ViewOn);
    OwnPanelColours(opt_UnitsMil);  OwnPanelColours(opt_UnitsMm);
    OwnPanelColours(sep_Cfg1);      OwnPanelColours(sep_Cfg2);
    OwnPanelColours(sep_Cfg3);
    OwnPanelColours(opt_DeleteAllowed); OwnPanelColours(opt_DeleteRefused);
    OwnPanelColours(opt_CloseAllowed);  OwnPanelColours(opt_CloseRefused);
    OwnPanelColours(sep_Cfg4);      OwnPanelColours(sep_Cfg5);
    OwnPanelColours(sep_Cfg6);
    OwnPanelColours(opt_EcoAuto);   OwnPanelColours(opt_EcoManual);
    OwnPanelColours(sep_Cfg8);
    OwnPanelColours(opt_UsageOff);  OwnPanelColours(opt_UsageOn);
    OwnPanelColours(sep_Cfg9);      OwnPanelColours(opt_RouteEnforced);
    OwnPanelColours(opt_RouteAdvisory);  OwnPanelColours(opt_RouteOff);
    OwnPanelColours(sep_Cfg10);     OwnPanelColours(opt_Basic3dNotAllowed);
    OwnPanelColours(opt_Basic3dAllowed);
    OwnPanelColours(opt_AutorouterNotAllowed);
    OwnPanelColours(opt_AutorouterAllowed);
End;


{ Saving allowed: an ordinary button. Off: amber, so it cannot be missed }
{ while edits are piling up unsaved in Altium.                           }
Procedure PaintSavingSwitch(Dummy : Integer);
Begin
    Try
        If SavingOff Then
        Begin
            btn_Saving.Caption := UiText('Saving OFF');
            btn_Saving.Color := COLOR_ACCENT_AMBER;
            btn_Saving.Font.Color := $00111111;
            ico_Saving.Font.Color := $00111111;
            SetTip(btn_Saving, TIP_SAVING_OFF);
            SetTip(ico_Saving, TIP_SAVING_OFF);
        End
        Else
        Begin
            btn_Saving.Caption := UiText('Saving on');
            btn_Saving.Color := COLOR_BG_ELEVATED;
            btn_Saving.Font.Color := COLOR_TEXT_BODY;
            ico_Saving.Font.Color := COLOR_TEXT_BODY;
            SetTip(btn_Saving, TIP_SAVING_ON);
            SetTip(ico_Saving, TIP_SAVING_ON);
        End;
    Except End;
End;


{ One option of a choice: the chosen one filled, the others flat and grey. }
Procedure PaintOption(Pnl : TPanel; Chosen : Boolean);
Begin
    Try
        If Chosen Then
        Begin
            Pnl.Color := COLOR_ACCENT_BLUE;
            Pnl.Font.Color := $00111111;
        End
        Else
        Begin
            Pnl.Color := COLOR_BG_BASE;
            Pnl.Font.Color := COLOR_TEXT_MUTED;
        End;
    Except End;
End;

{ A restrictive choice, once chosen, shows amber like Saving OFF. }
Procedure PaintWarnOption(Pnl : TPanel; Chosen : Boolean);
Begin
    Try
        If Chosen Then
        Begin
            Pnl.Color := COLOR_ACCENT_AMBER;
            Pnl.Font.Color := $00111111;
        End
        Else
        Begin
            Pnl.Color := COLOR_BG_BASE;
            Pnl.Font.Color := COLOR_TEXT_MUTED;
        End;
    Except End;
End;

{ The value format on the Config tab, with what the choice does. }
Procedure PaintValueFormat(Dummy : Integer);
Begin
    Try
        PaintOption(opt_FmtNone, ValueFormat = 'none');
        PaintOption(opt_FmtRkm, ValueFormat = 'rkm');
        PaintOption(opt_FmtSi, (ValueFormat = 'si') And (ValueUnit <> 'with'));
        PaintOption(opt_FmtSiUnit, (ValueFormat = 'si') And (ValueUnit = 'with'));
        If ValueFormat = 'rkm' Then
            lbl_CfgValueHint.Caption := UiText('RKM code of IEC 60062, the letter in '
                + 'place of the decimal point: 4K7, 2u2, 100n, 3V3, 0R1.')
        Else If (ValueFormat = 'si') And (ValueUnit = 'with') Then
            lbl_CfgValueHint.Caption := UiText('A decimal point and an SI prefix, '
                + 'with the unit: 4.7k, 2.2uF, 100nF, 10uH, 3.3V. Resistors '
                + 'carry no unit.')
        Else If ValueFormat = 'si' Then
            lbl_CfgValueHint.Caption := UiText('A decimal point and an SI prefix: '
                + '4.7k, 2.2u, 100n, 3.3V, 0.1.')
        Else
            lbl_CfgValueHint.Caption := UiText('Values are left as they are written. '
                + 'Nothing is reformatted.');
    Except End;
End;


{ A check on the Config tab is off when its name is in ChecksOff. }
Function CheckIsOff(CheckName : String) : Boolean;
Begin
    Result := Pos(',' + CheckName + ',', ',' + ChecksOff + ',') > 0;
End;

{ The checks on the Config tab: On is the default, Off shows amber, and the }
{ hint names every check that is off.                                      }
Procedure PaintChecks(Dummy : Integer);
Var
    Off : String;
Begin
    Try
        Off := '';
        PaintOption(opt_ChkFpOn, Not CheckIsOff('footprint_drawing'));
        PaintWarnOption(opt_ChkFpOff, CheckIsOff('footprint_drawing'));
        If CheckIsOff('footprint_drawing') Then
        Begin
            If Off <> '' Then Off := Off + UiText(', ');
            Off := Off + UiText('footprints vs drawing');
        End;
        PaintOption(opt_ChkSymOn, Not CheckIsOff('symbol_pins'));
        PaintWarnOption(opt_ChkSymOff, CheckIsOff('symbol_pins'));
        If CheckIsOff('symbol_pins') Then
        Begin
            If Off <> '' Then Off := Off + UiText(', ');
            Off := Off + UiText('symbols vs pin table');
        End;
        PaintOption(opt_ChkPadOn, Not CheckIsOff('pins_pads'));
        PaintWarnOption(opt_ChkPadOff, CheckIsOff('pins_pads'));
        If CheckIsOff('pins_pads') Then
        Begin
            If Off <> '' Then Off := Off + UiText(', ');
            Off := Off + UiText('pins vs pads');
        End;
        PaintOption(opt_ChkBodyOn, Not CheckIsOff('model_body'));
        PaintWarnOption(opt_ChkBodyOff, CheckIsOff('model_body'));
        If CheckIsOff('model_body') Then
        Begin
            If Off <> '' Then Off := Off + UiText(', ');
            Off := Off + UiText('3D bodies vs drawing');
        End;
        PaintOption(opt_ChkSpiceOn, Not CheckIsOff('spice_model'));
        PaintWarnOption(opt_ChkSpiceOff, CheckIsOff('spice_model'));
        If CheckIsOff('spice_model') Then
        Begin
            If Off <> '' Then Off := Off + UiText(', ');
            Off := Off + UiText('SPICE model files');
        End;
        PaintOption(opt_ChkFabOn, Not CheckIsOff('fab_export'));
        PaintWarnOption(opt_ChkFabOff, CheckIsOff('fab_export'));
        If CheckIsOff('fab_export') Then
        Begin
            If Off <> '' Then Off := Off + UiText(', ');
            Off := Off + UiText('fab exports');
        End;
        If Off = '' Then
            lbl_CfgChecksHint.Caption := UiText('Every check runs before a part is '
                + 'built or fab files are written.')
        Else
            lbl_CfgChecksHint.Caption := UiText('Off: ') + Off + UiText('. Those run without '
                + 'the check, and each result says it was skipped.');
    Except End;
End;

{ The agent and view settings on the Config tab, with what each does. }
Procedure PaintAgentSettings(Dummy : Integer);
Begin
    Try
        PaintOption(opt_EditsAllowed, EditsMode <> 'readonly');
        PaintWarnOption(opt_EditsReadOnly, EditsMode = 'readonly');
        If EditsMode = 'readonly' Then
            lbl_CfgEditsHint.Caption := UiText('Read-only: every command that changes '
                + 'a design is refused. Reads, checks and exports still run.')
        Else
            lbl_CfgEditsHint.Caption := UiText('The AI may change the open designs.');
        PaintOption(opt_DeleteAllowed, DeletingMode <> 'refused');
        PaintWarnOption(opt_DeleteRefused, DeletingMode = 'refused');
        If DeletingMode = 'refused' Then
            lbl_CfgDeleteHint.Caption := UiText('Refused: nothing is deleted or '
                + 'removed. Other edits still run.')
        Else
            lbl_CfgDeleteHint.Caption := UiText('The AI may delete objects, parts, '
                + 'nets, rules and the like.');
        PaintOption(opt_CloseAllowed, ClosingMode <> 'refused');
        PaintWarnOption(opt_CloseRefused, ClosingMode = 'refused');
        If ClosingMode = 'refused' Then
            lbl_CfgCloseHint.Caption := UiText('Refused: the AI cannot close a '
                + 'document or a project.')
        Else
            lbl_CfgCloseHint.Caption := UiText('The AI may close documents and projects.');
        PaintOption(opt_AutoOn, UiAutomationMode <> 'off');
        PaintWarnOption(opt_AutoOff, UiAutomationMode = 'off');
        If UiAutomationMode = 'off' Then
            lbl_CfgAutoHint.Caption := UiText('Off: the AI cannot pick menus, press '
                + 'dialog buttons or type. Some tasks have no other route.')
        Else
            lbl_CfgAutoHint.Caption := UiText('The AI may pick menus, press dialog '
                + 'buttons and type where there is no API route.');
        PaintOption(opt_ViewOff, KeepInViewMode <> 'on');
        PaintOption(opt_ViewOn, KeepInViewMode = 'on');
        If KeepInViewMode = 'on' Then
            lbl_CfgViewHint.Caption := UiText('After each edit the window is fitted '
                + 'to the board outline or the sheet, at most every 2 seconds.')
        Else
            lbl_CfgViewHint.Caption := UiText('The view stays where you put it.');
        PaintOption(opt_UnitsMil, LengthUnits <> 'mm');
        PaintOption(opt_UnitsMm, LengthUnits = 'mm');
        If LengthUnits = 'mm' Then
            lbl_CfgUnitsHint.Caption := UiText('New AI sessions give and read lengths '
                + 'in millimetres.')
        Else
            lbl_CfgUnitsHint.Caption := UiText('New AI sessions give and read lengths '
                + 'in mils.');
        PaintOption(opt_EcoAuto, DialogMode <> 'manual');
        PaintOption(opt_EcoManual, DialogMode = 'manual');
        If DialogMode = 'manual' Then
            lbl_CfgEcoHint.Caption := UiText('A dialog a tool opens waits for you '
                + 'to answer it.')
        Else
            lbl_CfgEcoHint.Caption := UiText('The AI answers the dialogs its tools '
                + 'open: change orders, teardrops.');
        PaintOption(opt_UsageOff, UsageMode <> 'on');
        PaintOption(opt_UsageOn, UsageMode = 'on');
        If UsageMode = 'on' Then
            lbl_CfgUsageHint.Caption := UiText('Each tool call''s token cost is '
                + 'counted, for the dashboard and eda-agent usage.')
        Else
            lbl_CfgUsageHint.Caption := UiText('Tool calls are not counted.');
        PaintOption(opt_RouteEnforced, (RoutingMode <> 'advisory') And (RoutingMode <> 'off'));
        PaintOption(opt_RouteAdvisory, RoutingMode = 'advisory');
        PaintOption(opt_RouteOff, RoutingMode = 'off');
        If RoutingMode = 'off' Then
            lbl_CfgRoutingHint.Caption := UiText('No brief is asked for and nothing '
                + 'waits on findings. The AI''s rules are still obeyed.')
        Else If RoutingMode = 'advisory' Then
            lbl_CfgRoutingHint.Caption := UiText('Findings are reported; nothing waits '
                + 'for the AI to answer them.')
        Else
            lbl_CfgRoutingHint.Caption := UiText('Critical nets need a sourced brief; '
                + 'each finding is answered before a round is written.');
        PaintOption(opt_AutorouterNotAllowed, AutorouterMode <> 'allowed');
        PaintOption(opt_AutorouterAllowed, AutorouterMode = 'allowed');
        If AutorouterMode = 'allowed' Then
            lbl_CfgAutorouterHint.Caption := UiText('The AI may start Altium''s '
                + 'autorouter when you ask for it.')
        Else
            lbl_CfgAutorouterHint.Caption := UiText('The AI routes with the EDA '
                + 'Agent router and cannot start Altium''s autorouter.');
        PaintOption(opt_Basic3dNotAllowed, Basic3dMode <> 'allowed');
        PaintOption(opt_Basic3dAllowed, Basic3dMode = 'allowed');
        If Basic3dMode = 'allowed' Then
            lbl_CfgBasic3dHint.Caption := UiText('A footprint may keep extruded boxes, '
                + 'cylinders or spheres as its 3D model.')
        Else
            lbl_CfgBasic3dHint.Caption := UiText('Footprints with only extruded boxes, '
                + 'cylinders or spheres are reported, and you are asked before '
                + 'each is replaced with a STEP model from its drawing.');
        PaintChecks(0);
    Except End;
End;


Procedure pnl_KPIsResize(Sender : TObject);
Var
    CardWidth : Integer;
Begin
    CardWidth := (pnl_KPIs.ClientWidth - 34) Div 4;
    If CardWidth < 80 Then CardWidth := 80;
    pnl_K1.Left := 8; pnl_K1.Width := CardWidth;
    pnl_K2.Left := 14 + CardWidth; pnl_K2.Width := CardWidth;
    pnl_K3.Left := 20 + (CardWidth * 2); pnl_K3.Width := CardWidth;
    pnl_K4.Left := 26 + (CardWidth * 3); pnl_K4.Width := CardWidth;
    lbl_LblUp.Width := CardWidth; lbl_ValUp.Width := CardWidth;
    lbl_LblReq.Width := CardWidth; lbl_ValReq.Width := CardWidth;
    lbl_LblMs.Width := CardWidth; lbl_ValMs.Width := CardWidth;
    lbl_LblStop.Width := CardWidth; lbl_ValStop.Width := CardWidth;
End;

Procedure pnl_ControlsResize(Sender : TObject);
Var
    ColWidth, HideWidth, SlowWidth, TopWidth, RightPos : Integer;
Begin
    ColWidth := (pnl_Controls.ClientWidth - 22) Div 3;
    btn_OpenWeb.Left := 8; btn_OpenWeb.Width := ColWidth;
    btn_Pause.Left := 11 + ColWidth; btn_Pause.Width := ColWidth;
    btn_Renew.Left := 14 + (ColWidth * 2); btn_Renew.Width := ColWidth;
    btn_ClearLog.Left := 8; btn_ClearLog.Width := ColWidth;
    btn_Saving.Left := 11 + ColWidth; btn_Saving.Width := ColWidth;
    btn_Detach.Left := 14 + (ColWidth * 2); btn_Detach.Width := ColWidth;
    HideWidth := 78; SlowWidth := 72; TopWidth := 70;
    RightPos := pnl_Controls.ClientWidth - 8;
    chk_OnTop.Width := TopWidth; chk_OnTop.Left := RightPos - TopWidth;
    RightPos := chk_OnTop.Left - 6;
    chk_OnlySlow.Width := SlowWidth; chk_OnlySlow.Left := RightPos - SlowWidth;
    RightPos := chk_OnlySlow.Left - 6;
    chk_HidePings.Width := HideWidth; chk_HidePings.Left := RightPos - HideWidth;
    edt_Filter.Left := 30; edt_Filter.Width := chk_HidePings.Left - 38;
    If edt_Filter.Width < 40 Then edt_Filter.Width := 40;
End;

Procedure pnl_TabBarResize(Sender : TObject);
Begin
    btn_CopyLog.Left := pnl_TabBar.ClientWidth - btn_CopyLog.Width - 8;
    btn_SponsorHeart.Left := btn_CopyLog.Left - btn_SponsorHeart.Width - 4;
    tab_Log.Width := (btn_SponsorHeart.Left - 126) Div 3;
    tab_Perf.Width := tab_Log.Width;
    tab_Config.Width := tab_Log.Width;
    tab_Perf.Left := tab_Log.Left + tab_Log.Width + 4;
    tab_Config.Left := tab_Perf.Left + tab_Perf.Width + 4;
    lbl_LogHint.Left := tab_Config.Left + tab_Config.Width + 6;
    lbl_LogHint.Width := btn_SponsorHeart.Left - lbl_LogHint.Left - 6;
End;

Procedure pnl_SponsorResize(Sender : TObject);
Begin
    btn_SponsorClose.Left := pnl_Sponsor.ClientWidth - btn_SponsorClose.Width - 6;
    btn_Sponsor.Left := btn_SponsorClose.Left - btn_Sponsor.Width - 8;
    lbl_SponsorTitle.Width := btn_Sponsor.Left - lbl_SponsorTitle.Left - 6;
    lbl_Sponsor.Width := btn_Sponsor.Left - lbl_Sponsor.Left - 6;
End;

Procedure pnl_FooterResize(Sender : TObject);
Begin
    btn_CopyCmd.Left := pnl_Footer.ClientWidth - btn_CopyCmd.Width - 8;
    lbl_FooterHint.Width := 70;
    lbl_LaunchCmd.Left := 78;
    lbl_LaunchCmd.Width := btn_CopyCmd.Left - lbl_LaunchCmd.Left - 6;
End;

Procedure scr_ConfigResize(Sender : TObject);
Var
    W : Integer;
Begin
    W := scr_Config.ClientWidth - 24;
    If W < 200 Then W := 200;
    lbl_CfgGrpPerm.Width := W; lbl_CfgGrpView.Width := W;
    lbl_CfgGrpValues.Width := W; lbl_CfgGrpEco.Width := W;
    lbl_CfgGrpChecks.Width := W; lbl_CfgGrpUsage.Width := W;
    lbl_CfgGrpRouting.Width := W; lbl_CfgGrpModels.Width := W;
    lbl_CfgEditsHint.Width := W; lbl_CfgDeleteHint.Width := W;
    lbl_CfgCloseHint.Width := W; lbl_CfgAutoHint.Width := W;
    lbl_CfgViewHint.Width := W; lbl_CfgUnitsHint.Width := W;
    lbl_CfgValueHint.Width := W; lbl_CfgEcoHint.Width := W;
    lbl_CfgChecksHint.Width := W; lbl_CfgUsageHint.Width := W;
    lbl_CfgRoutingHint.Width := W; lbl_CfgAutorouterHint.Width := W;
    lbl_CfgBasic3dHint.Width := W;
    sep_Cfg1.Width := W; sep_Cfg2.Width := W; sep_Cfg3.Width := W;
    sep_Cfg4.Width := W; sep_Cfg5.Width := W; sep_Cfg6.Width := W;
    sep_Cfg7.Width := W; sep_Cfg8.Width := W; sep_Cfg9.Width := W;
    sep_Cfg10.Width := W;
End;

Procedure StatusFormResize(Sender : TObject);
Begin
    btn_Help.Left := pnl_Header.ClientWidth - btn_Help.Width - 6;
    btn_Language.Left := btn_Help.Left - btn_Language.Width - 4;
    lbl_Version.Left := btn_Language.Left - lbl_Version.Width - 4;
    btn_Update.Left := lbl_Version.Left - btn_Update.Width - 2;
    lbl_Status.Width := btn_Update.Left - lbl_Status.Left - 4;
End;

{ The hint beside the tabs, the Copy tip and the Perf header follow the tab }
{ showing and the window language.                                          }
Procedure ApplyTabTexts(Dummy : Integer);
Begin
    Try
        If mmo_Perf.Visible Then
        Begin
            lbl_LogHint.Caption := UiText('in order first run');
            SetTip(btn_CopyLog, 'Copy performance data');
        End
        Else
        Begin
            lbl_LogHint.Caption := UiText('newest at top');
            SetTip(btn_CopyLog, 'Copy log');
        End;
        If mmo_Perf.Lines.Count >= 2 Then mmo_Perf.Lines[0] := PerfHeader(0);
    Except End;
End;

Procedure ApplyStaticCaptions(Dummy : Integer);
Begin
    lbl_LblUp.Caption := UiText('UPTIME'); lbl_LblReq.Caption := UiText('REQUESTS');
    lbl_LblMs.Caption := UiText('BUSY TIME'); lbl_LblStop.Caption := UiText('AUTO-OFF IN');
    btn_Help.Caption := UiText('Help');
    btn_OpenWeb.Caption := UiText('Dashboard'); btn_Renew.Caption := UiText('Renew');
    btn_ClearLog.Caption := UiText('Clear log'); btn_Detach.Caption := UiText('Detach');
    SetCheckCaption(chk_HidePings, HidePingsFlag, 'Hide pings');
    SetCheckCaption(chk_OnlySlow, OnlySlowFlag, 'Slow only');
    SetCheckCaption(chk_OnTop, AlwaysOnTopFlag, 'On top');
    tab_Log.Caption := UiText('Log'); tab_Perf.Caption := UiText('Perf');
    tab_Config.Caption := UiText('Config'); ApplyTabTexts(0);
    lbl_FooterHint.Caption := UiText('Standalone:');
    btn_Sponsor.Caption := UiText('Sponsor');
    lbl_SponsorTitle.Caption := UiText('Finding eda-agent useful?');
    lbl_Sponsor.Caption := UiText('Building it takes many hours of development and testing. Sponsoring helps fund new features and ongoing maintenance.');
    lbl_CfgGrpPerm.Caption := UiText('PERMISSIONS'); lbl_CfgEdits.Caption := UiText('Edits to designs');
    opt_EditsAllowed.Caption := UiText('Allowed'); opt_EditsReadOnly.Caption := UiText('Read-only');
    lbl_CfgDelete.Caption := UiText('Deleting'); opt_DeleteAllowed.Caption := UiText('Allowed');
    opt_DeleteRefused.Caption := UiText('Refused'); lbl_CfgClose.Caption := UiText('Closing documents');
    opt_CloseAllowed.Caption := UiText('Allowed'); opt_CloseRefused.Caption := UiText('Refused');
    lbl_CfgAuto.Caption := UiText('Menus, dialogs, keys'); opt_AutoOn.Caption := UiText('On');
    opt_AutoOff.Caption := UiText('Off'); lbl_CfgGrpView.Caption := UiText('VIEW');
    lbl_CfgView.Caption := UiText('Keep board in view'); opt_ViewOff.Caption := UiText('Off');
    opt_ViewOn.Caption := UiText('On'); lbl_CfgUnits.Caption := UiText('Lengths in');
    opt_UnitsMil.Caption := 'mil'; opt_UnitsMm.Caption := 'mm';
    lbl_CfgGrpValues.Caption := UiText('VALUES'); lbl_CfgValue.Caption := UiText('Component value format');
    opt_FmtNone.Caption := UiText('None'); opt_FmtRkm.Caption := '4K7  2u2';
    opt_FmtSi.Caption := '4.7k  2.2u'; opt_FmtSiUnit.Caption := '4.7k  2.2uF';
    lbl_CfgGrpEco.Caption := UiText('DIALOGS'); lbl_CfgEco.Caption := UiText('Tool dialogs');
    opt_EcoAuto.Caption := UiText('Automatic'); opt_EcoManual.Caption := UiText('Manual');
    lbl_CfgGrpChecks.Caption := UiText('CHECKS'); lbl_CfgChkFp.Caption := UiText('Footprint vs drawing');
    lbl_CfgChkSym.Caption := UiText('Symbol vs pin table'); lbl_CfgChkPad.Caption := UiText('Symbol pins vs pads');
    lbl_CfgChkBody.Caption := UiText('3D body vs drawing'); lbl_CfgChkSpice.Caption := UiText('SPICE model file');
    lbl_CfgChkFab.Caption := UiText('Fab export');
    opt_ChkFpOn.Caption := UiText('On'); opt_ChkFpOff.Caption := UiText('Off');
    opt_ChkSymOn.Caption := UiText('On'); opt_ChkSymOff.Caption := UiText('Off');
    opt_ChkPadOn.Caption := UiText('On'); opt_ChkPadOff.Caption := UiText('Off');
    opt_ChkBodyOn.Caption := UiText('On'); opt_ChkBodyOff.Caption := UiText('Off');
    opt_ChkSpiceOn.Caption := UiText('On'); opt_ChkSpiceOff.Caption := UiText('Off');
    opt_ChkFabOn.Caption := UiText('On'); opt_ChkFabOff.Caption := UiText('Off');
    lbl_CfgGrpUsage.Caption := UiText('DIAGNOSTICS'); lbl_CfgUsage.Caption := UiText('Token count');
    opt_UsageOn.Caption := UiText('On'); opt_UsageOff.Caption := UiText('Off');
    lbl_CfgGrpRouting.Caption := UiText('ROUTING'); lbl_CfgRouting.Caption := UiText('Routing discipline');
    opt_RouteEnforced.Caption := UiText('Enforced'); opt_RouteAdvisory.Caption := UiText('Advisory');
    opt_RouteOff.Caption := UiText('Off'); lbl_CfgAutorouter.Caption := UiText('Altium autorouter');
    opt_AutorouterNotAllowed.Caption := UiText('Not allowed'); opt_AutorouterAllowed.Caption := UiText('Allowed');
    lbl_CfgGrpModels.Caption := UiText('3D MODELS'); lbl_CfgBasic3d.Caption := UiText('Basic 3D models');
    opt_Basic3dNotAllowed.Caption := UiText('Not allowed'); opt_Basic3dAllowed.Caption := UiText('Allowed');
    If LanguageMode = 0 Then btn_Language.Caption := UiText('Auto')
    Else If CurrentUiLanguage = 'zh' Then btn_Language.Caption := #20013#25991
    Else btn_Language.Caption := 'EN';
End;

Procedure ApplyWindowLanguage(Dummy : Integer);
Begin
    ApplyStaticCaptions(0);
    ApplyTips(0);
    If PausedFlag Then
    Begin
        btn_Pause.Caption := UiText('Resume');
        SetTip(btn_Pause, TIP_RESUME);
    End
    Else btn_Pause.Caption := UiText('Pause');
    If OpenWebEnabled Then
    Begin
        SetTip(btn_OpenWeb, TIP_OPENWEB_ON);
        SetTip(ico_OpenWeb, TIP_OPENWEB_ON);
    End;
    PaintSavingSwitch(0);
    PaintValueFormat(0);
    PaintAgentSettings(0);
    PaintChecks(0);
    StatusFormResize(StatusForm);
    If Not InFlightActive Then
    Begin
        If PausedFlag Then lbl_Status.Caption := UiText('paused')
        Else lbl_Status.Caption := UiText('idle');
    End;
    If CopyCommandDone Then SetTip(btn_CopyCmd, 'Copied');
    If LastNoticeText <> '' Then
        Try lbl_LastErr.Caption := UiText(LastNoticeText); Except End;
End;

Procedure btn_LanguageClick(Sender : TObject);
Begin
    LanguageMode := LanguageMode + 1;
    If LanguageMode > 2 Then LanguageMode := 0;
    If LanguageMode = 0 Then CurrentUiLanguage := AltiumUiLanguage
    Else If LanguageMode = 1 Then CurrentUiLanguage := 'zh'
    Else CurrentUiLanguage := 'en';
    ApplyWindowLanguage(0);
End;

{ Sponsor note ============================================================= }
{ A tinted strip under the log asks for sponsorship. Closing it writes a    }
{ marker file to the workspace so it stays closed on later runs; the heart  }
{ in the tab bar keeps the link reachable. The browser is opened by the     }
{ MCP server, through the same sentinel file the Dashboard button uses.     }

Function SponsorNoteClosed(Dummy : Integer) : Boolean;
Begin
    Result := False;
    Try Result := FileExists(WorkspaceDir + SPONSOR_CLOSED_FILE); Except End;
End;

Procedure UpdateSponsorNote(Dummy : Integer);
Begin
    Try
        pnl_Sponsor.Visible := mmo_Log.Visible And Not SponsorNoteClosed(0);
    Except End;
End;

Procedure btn_SponsorClick(Sender : TObject);
Begin
    Try
        WriteFileContent(WorkspaceDir + 'open_dashboard.url', SPONSOR_URL);
        ShowNotice('');
    Except End;
End;

Procedure btn_SponsorEnter(Sender : TObject);
Begin Try btn_Sponsor.Color := COLOR_SPONSOR_HOVER; Except End; End;

Procedure btn_SponsorLeave(Sender : TObject);
Begin Try btn_Sponsor.Color := COLOR_SPONSOR_BUTTON; Except End; End;

Procedure btn_SponsorCloseClick(Sender : TObject);
Begin
    Try WriteFileContent(WorkspaceDir + SPONSOR_CLOSED_FILE, 'closed'); Except End;
    Try pnl_Sponsor.Visible := False; Except End;
End;

Procedure btn_SponsorCloseEnter(Sender : TObject);
Begin Try btn_SponsorClose.Font.Color := COLOR_TEXT_BODY; Except End; End;

Procedure btn_SponsorCloseLeave(Sender : TObject);
Begin Try btn_SponsorClose.Font.Color := COLOR_TEXT_FAINT; Except End; End;

Procedure btn_SponsorHeartEnter(Sender : TObject);
Begin Try btn_SponsorHeart.Color := COLOR_BG_HOVER; Except End; End;

Procedure btn_SponsorHeartLeave(Sender : TObject);
Begin Try btn_SponsorHeart.Color := COLOR_BG_CARD; Except End; End;


{ Altium can replace the DFM font and charset when it loads a script form.
  Restore both after Show so the private-use glyphs use their icon font. }
Procedure RestoreActionIconFont(Btn : TPanel);
Begin
    Btn.Font.Name := 'Segoe MDL2 Assets';
    Btn.Font.Charset := 0;   { ANSI_CHARSET selects the icon typeface. }
End;

Procedure RestoreIconLabelFont(Lbl : TLabel);
Begin
    Lbl.Font.Name := 'Segoe MDL2 Assets';
    Lbl.Font.Charset := 0;
End;

{ Every control the DFM draws in the icon font. }
Procedure RestoreIconFonts(Dummy : Integer);
Begin
    RestoreActionIconFont(btn_Update);
    RestoreActionIconFont(btn_SponsorHeart);
    RestoreActionIconFont(btn_CopyLog);
    RestoreActionIconFont(btn_SponsorClose);
    RestoreActionIconFont(btn_CopyCmd);
    RestoreIconLabelFont(ico_OpenWeb);
    RestoreIconLabelFont(ico_Pause);
    RestoreIconLabelFont(ico_Resume);
    RestoreIconLabelFont(ico_Renew);
    RestoreIconLabelFont(ico_ClearLog);
    RestoreIconLabelFont(ico_Saving);
    RestoreIconLabelFont(ico_Detach);
    RestoreIconLabelFont(ico_Filter);
    RestoreIconLabelFont(ico_Sponsor);
End;


{ Hidden from the Run Script dialog by its argument. StartMCPServer
  calls it at startup, so the form appears without anyone choosing it. }
Procedure ShowStatusForm(Dummy : Integer);
Var
    NewLeft, NewTop : Integer;
    AvailL, AvailT, AvailW, AvailH : Integer;
    Margin, TaskbarH : Integer;
Begin
    Try
        EnsureStatusBuffers(0);
        HidePingsFlag   := True;
        OnlySlowFlag    := False;
        AlwaysOnTopFlag := True;
        PausedFlag      := False;
        RenewRequested  := False;
        InFlightActive  := False;
        SpinnerFrame    := 0;
        FilterText      := '';
        LastPingMs      := 0;
        OpenWebEnabled  := False;
        CopyCommandDone := False;
        LastNoticeText := '';
        LanguageMode := 0;
        AltiumUiLanguage := 'en';
        Try
            If FileExists(WorkspaceDir + 'mcp_config.json') Then
                If LowerCase(ExtractJsonValue(ReadFileContent(WorkspaceDir + 'mcp_config.json'), 'ui_language')) = 'zh' Then
                    AltiumUiLanguage := 'zh';
        Except AltiumUiLanguage := 'en'; End;
        CurrentUiLanguage := AltiumUiLanguage;

        OwnAllPanelColours(0);
        Try
            If Application.HintHidePause < 30000 Then
            Begin
                SavedHintHidePause := Application.HintHidePause;
                Application.HintHidePause := 30000;
            End;
        Except End;
        ApplyWindowLanguage(0);
        ApplyAlwaysOnTop(0);

        ResetPerfStats(0);

        { Position bottom-right of the work area with margin.              }
        Margin := 24;
        AvailL := 0;
        AvailT := 0;
        AvailW := Screen.Width;
        AvailH := Screen.Height - 40;
        Try
            AvailL := Screen.WorkAreaLeft;
            AvailT := Screen.WorkAreaTop;
            AvailW := Screen.WorkAreaWidth;
            AvailH := Screen.WorkAreaHeight;
        Except End;
        NewLeft := AvailL + AvailW - StatusForm.Width  - Margin;
        NewTop  := AvailT + AvailH - StatusForm.Height - Margin;
        { An auto-hidden taskbar reserves no work area: the whole screen  }
        { is reported, and the taskbar covers the window's foot when it   }
        { slides up. The window then ends a taskbar's height above the    }
        { screen's foot (48 px at 96 dpi on Windows 11), no margin more.  }
        If AvailT + AvailH >= Screen.Height Then
        Begin
            TaskbarH := 48;
            Try TaskbarH := (48 * Screen.PixelsPerInch) Div 96; Except End;
            NewTop := AvailT + AvailH - StatusForm.Height - TaskbarH;
        End;
        If NewLeft < AvailL Then NewLeft := AvailL;
        If NewTop  < AvailT Then NewTop  := AvailT;
        Try StatusForm.Left := NewLeft; Except End;
        Try StatusForm.Top  := NewTop;  Except End;

        If Not StatusForm.Visible Then StatusForm.Show;
        RestoreIconFonts(0);
        StatusFormResize(StatusForm);
        Try lbl_Version.Caption := 'v' + SCRIPT_VERSION; Except End;
        Try pnl_StatusDot.Color := COLOR_ACCENT_GREEN; Except End;
        Try lbl_Status.Caption := UiText('idle'); Except End;
        ShowNotice('');
        { Button is always enabled: dashboard can run standalone. }
        UpdateOpenWebState(0);
        UpdateSponsorNote(0);
    Except End;
End;

Procedure HideStatusForm(Dummy : Integer);
Begin
    Try
        If StatusForm.Visible Then StatusForm.Hide;
    Except End;
    Try
        If SavedHintHidePause > 0 Then Application.HintHidePause := SavedHintHidePause;
    Except End;
End;


{ StatusFormClose lives at the END of this unit: closing the form has to     }
{ finalise the pump, and the pump is defined down there. DelphiScript has no }
{ forward declarations, and a DFM handler binds by name anywhere within the  }
{ form's own unit, so position does not affect the binding.                   }


{ Action buttons ============================================================ }

Procedure btn_DetachClick(Sender : TObject);
Begin
    Try Running := False; Except End;
End;

Procedure btn_ClearLogClick(Sender : TObject);
Begin
    Try mmo_Log.Lines.Clear; Except End;
    ShowNotice('');
End;

Procedure btn_PauseClick(Sender : TObject);
Begin
    Try
        PausedFlag := Not PausedFlag;
        If PausedFlag Then
        Begin
            btn_Pause.Caption := UiText('Resume');
            btn_Pause.Color := COLOR_ACCENT_AMBER;
            btn_Pause.Font.Color := $00111111;
            Try ico_Pause.Visible := False; Except End;
            Try ico_Resume.Visible := True; Except End;
            SetTip(btn_Pause, TIP_RESUME);
            pnl_StatusDot.Color := COLOR_TEXT_FAINT;
            lbl_Status.Caption := UiText('paused');
            lbl_Status.Font.Color := COLOR_TEXT_MUTED;
        End
        Else
        Begin
            btn_Pause.Caption := UiText('Pause');
            btn_Pause.Color := COLOR_BG_ELEVATED;
            btn_Pause.Font.Color := COLOR_TEXT_BODY;
            Try ico_Resume.Visible := False; Except End;
            Try ico_Pause.Visible := True; Except End;
            SetTip(btn_Pause, TIP_PAUSE);
            If Not InFlightActive Then
            Begin
                pnl_StatusDot.Color := COLOR_ACCENT_GREEN;
                lbl_Status.Caption := UiText('idle');
                lbl_Status.Font.Color := COLOR_TEXT_BODY;
            End;
        End;
    Except End;
End;

Procedure btn_RenewClick(Sender : TObject);
Begin
    { Signal the Dispatcher to reset its REAL idle deadline (LastActivityMs,}
    { local to StartMCPServer) on its next poll -- without this the renew    }
    { only moved the visible countdown and the bridge still auto-shut-down.  }
    Try RenewRequested := True; Except End;
    { Also reset the local tick so the visible countdown jumps back to the   }
    { full window immediately, without waiting for the next poll.            }
    Try LastActivityTick := GetTickCount; Except End;
End;

{ Double-click on the auto-off card: "always on" (no auto-off) or back to  }
{ the countdown, from the full configured period. For this session only;   }
{ mcp_config.json keeps its auto_shutdown_ms.                              }
Procedure pnl_K4DblClick(Sender : TObject);
Begin
    If AutoShutdownMs > 0 Then
        AutoShutdownMs := 0
    Else
    Begin
        AutoShutdownMs := ConfiguredShutdownMs;
        If AutoShutdownMs = 0 Then AutoShutdownMs := 600000;
        { Start from the full period, as Renew does. }
        Try RenewRequested := True; Except End;
        Try LastActivityTick := GetTickCount; Except End;
    End;
    ColorCountdown(AutoShutdownMs Div 1000);
End;


{ Open the web dashboard. Writes a sentinel file the Python dashboard polls }
{ and calls webbrowser.open() on. Sync round-trip would freeze the UI,      }
{ this hand-off is fire-and-forget. If the heartbeat says no dashboard is   }
{ running we surface the hint instead of writing a sentinel nobody reads.   }
Procedure btn_OpenWebClick(Sender : TObject);
Var
    SentinelPath : String;
Begin
    If Not OpenWebEnabled Then
    Begin
        ShowNotice('no dashboard running - copy the command below');
        Exit;
    End;
    Try
        SentinelPath := WorkspaceDir + 'open_dashboard.url';
        WriteFileContent(SentinelPath, 'http://127.0.0.1:8766/');
        ShowNotice('');
    Except End;
End;


{ Copy the dashboard standalone-launch command to the Windows clipboard. }
{ The status form's footer shows `eda-agent dashboard --port 8766` and  }
{ a Copy button so the user can paste it into a terminal to run the     }
{ dashboard without needing Claude / any MCP client open.                }
Procedure btn_CopyCmdClick(Sender : TObject);
Begin
    Try
        { Use the `python -m` form so the command works regardless of  }
        { whether the user has added Python's Scripts dir to PATH. The }
        { `eda-agent` console script is installed there by pip but the }
        { directory isn't on PATH by default on Windows.                }
        Clipboard.AsText := 'python -m eda_agent.server dashboard --port 8766';
        CopyCommandDone := True;
        SetTip(btn_CopyCmd, 'Copied');
    Except End;
End;


{ Copy whichever tab is showing, so a log or the timings can be pasted }
{ into a bug report.                                                   }
Procedure btn_CopyLogClick(Sender : TObject);
Begin
    Try
        If mmo_Perf.Visible Then
            Clipboard.AsText := mmo_Perf.Lines.Text
        Else
            Clipboard.AsText := mmo_Log.Lines.Text;
        btn_CopyLog.Caption := #59643;
    Except End;
End;

{ The tick shown after a copy turns back into the copy icon on leaving. }
Procedure btn_CopyLogLeave(Sender : TObject);
Begin Try btn_CopyLog.Caption := #59592; Except End; End;


{ Toggles ================================================================== }

Procedure chk_HidePingsClick(Sender : TObject);
Begin
    Try
        HidePingsFlag := Not HidePingsFlag;
        SetCheckCaption(chk_HidePings, HidePingsFlag, 'Hide pings');
        RebuildVisibleLog(0);
    Except End;
End;

Procedure chk_OnlySlowClick(Sender : TObject);
Begin
    Try
        OnlySlowFlag := Not OnlySlowFlag;
        SetCheckCaption(chk_OnlySlow, OnlySlowFlag, 'Slow only');
        RebuildVisibleLog(0);
    Except End;
End;

Procedure chk_OnTopClick(Sender : TObject);
Begin
    Try
        AlwaysOnTopFlag := Not AlwaysOnTopFlag;
        SetCheckCaption(chk_OnTop, AlwaysOnTopFlag, 'On top');
        ApplyAlwaysOnTop(0);
    Except End;
End;

{ The Saving switch. Turning it off stops every save the bridge makes, and }
{ the choice is written to the workspace so a restart keeps it.           }
Procedure btn_SavingClick(Sender : TObject);
Begin
    Try
        SavingOff := Not SavingOff;
        StoreSavingSwitch(0);
        PaintSavingSwitch(0);
        If SavingOff Then
            mmo_Log.Lines.Insert(0, '      saving switched OFF: the bridge writes no documents')
        Else
            mmo_Log.Lines.Insert(0, '      saving switched on');
    Except End;
End;

Procedure edt_FilterChange(Sender : TObject);
Begin
    Try FilterText := edt_Filter.Text; Except End;
    RebuildVisibleLog(0);
End;


{ Hover handlers ============================================================ }

Procedure btn_DetachEnter(Sender : TObject);
Begin Try btn_Detach.Color := $004040E0; Except End; End;
Procedure btn_DetachLeave(Sender : TObject);
Begin Try btn_Detach.Color := $003030C8; Except End; End;

Procedure btn_ClearLogEnter(Sender : TObject);
Begin Try btn_ClearLog.Color := COLOR_BG_HOVER; Except End; End;
Procedure btn_ClearLogLeave(Sender : TObject);
Begin Try btn_ClearLog.Color := COLOR_BG_ELEVATED; Except End; End;

Procedure btn_PauseEnter(Sender : TObject);
Begin
    Try
        If PausedFlag Then btn_Pause.Color := $0070B4F0
        Else btn_Pause.Color := COLOR_BG_HOVER;
    Except End;
End;
Procedure btn_PauseLeave(Sender : TObject);
Begin
    Try
        If PausedFlag Then btn_Pause.Color := COLOR_ACCENT_AMBER
        Else btn_Pause.Color := COLOR_BG_ELEVATED;
    Except End;
End;

Procedure btn_SavingEnter(Sender : TObject);
Begin
    Try
        If SavingOff Then btn_Saving.Color := $0070B4F0
        Else btn_Saving.Color := COLOR_BG_HOVER;
    Except End;
End;
Procedure btn_SavingLeave(Sender : TObject);
Begin
    PaintSavingSwitch(0);
End;

Procedure btn_RenewEnter(Sender : TObject);
Begin Try btn_Renew.Color := COLOR_BG_HOVER; Except End; End;
Procedure btn_RenewLeave(Sender : TObject);
Begin Try btn_Renew.Color := COLOR_BG_ELEVATED; Except End; End;

Procedure btn_OpenWebEnter(Sender : TObject);
Begin
    If OpenWebEnabled Then
        Try btn_OpenWeb.Color := COLOR_BG_HOVER; Except End;
End;
Procedure btn_OpenWebLeave(Sender : TObject);
Begin
    If OpenWebEnabled Then
        Try btn_OpenWeb.Color := COLOR_BG_ELEVATED; Except End
    Else
        Try btn_OpenWeb.Color := COLOR_BG_CARD; Except End;
End;

Procedure chk_HidePingsEnter(Sender : TObject);
Begin Try chk_HidePings.Color := COLOR_BG_HOVER; Except End; End;
Procedure chk_HidePingsLeave(Sender : TObject);
Begin LeaveToggle(chk_HidePings, HidePingsFlag); End;

Procedure chk_OnlySlowEnter(Sender : TObject);
Begin Try chk_OnlySlow.Color := COLOR_BG_HOVER; Except End; End;
Procedure chk_OnlySlowLeave(Sender : TObject);
Begin LeaveToggle(chk_OnlySlow, OnlySlowFlag); End;

Procedure chk_OnTopEnter(Sender : TObject);
Begin Try chk_OnTop.Color := COLOR_BG_HOVER; Except End; End;
Procedure chk_OnTopLeave(Sender : TObject);
Begin LeaveToggle(chk_OnTop, AlwaysOnTopFlag); End;

Procedure tab_LogEnter(Sender : TObject);
Begin
    Try
        If Not mmo_Log.Visible Then tab_Log.Color := $004A4A4A;
    Except End;
End;
Procedure tab_LogLeave(Sender : TObject);
Begin
    Try
        If mmo_Log.Visible Then tab_Log.Color := COLOR_BG_LOG
        Else tab_Log.Color := COLOR_BG_CARD;
    Except End;
End;

Procedure tab_PerfEnter(Sender : TObject);
Begin
    Try
        If Not mmo_Perf.Visible Then tab_Perf.Color := $004A4A4A;
    Except End;
End;
Procedure tab_PerfLeave(Sender : TObject);
Begin
    Try
        If mmo_Perf.Visible Then tab_Perf.Color := COLOR_BG_LOG
        Else tab_Perf.Color := COLOR_BG_CARD;
    Except End;
End;


{ Show one of the three tabs: 0 Log, 1 Perf, 2 Config. }
Procedure PaintTab(Pnl : TPanel; Open : Boolean);
Begin
    Try
        If Open Then
        Begin
            Pnl.Color := COLOR_BG_LOG;
            Pnl.Font.Color := COLOR_TEXT_BODY;
        End
        Else
        Begin
            Pnl.Color := COLOR_BG_CARD;
            Pnl.Font.Color := COLOR_TEXT_MUTED;
        End;
    Except End;
End;

Procedure ShowTab(Which : Integer);
Begin
    Try
        If Which = 1 Then RefreshPerfPanel(0);
        mmo_Log.Visible := Which = 0;
        mmo_Perf.Visible := Which = 1;
        pnl_Config.Visible := Which = 2;
        lbl_LogHint.Visible := Which <> 2;
        UpdateSponsorNote(0);
        btn_CopyLog.Visible := Which <> 2;
        ApplyTabTexts(0);
        PaintTab(tab_Log, Which = 0);
        PaintTab(tab_Perf, Which = 1);
        PaintTab(tab_Config, Which = 2);
    Except End;
End;

Procedure tab_LogClick(Sender : TObject);
Begin ShowTab(0); End;

Procedure tab_PerfClick(Sender : TObject);
Begin ShowTab(1); End;

Procedure tab_ConfigClick(Sender : TObject);
Begin ShowTab(2); End;

Procedure tab_ConfigEnter(Sender : TObject);
Begin
    Try
        If Not pnl_Config.Visible Then tab_Config.Color := $004A4A4A;
    Except End;
End;

Procedure tab_ConfigLeave(Sender : TObject);
Begin
    Try
        If pnl_Config.Visible Then tab_Config.Color := COLOR_BG_LOG
        Else tab_Config.Color := COLOR_BG_CARD;
    Except End;
End;

{ Open the help page in the browser, on a setting when one is named. The }
{ server or the dashboard, whichever takes the link file first, opens it; }
{ with neither running, it opens once one starts.                         }
Procedure OpenConfigHelp(Setting : String);
Begin
    Try
        WriteFileContent(WorkspaceDir + 'open_dashboard.url', 'help:' + Setting);
        ShowNotice('');
    Except End;
End;

{ The Help button at the top right of the window: the help page, which }
{ opens on labelled pictures of the window and explains every setting. }
Procedure btn_HelpClick(Sender : TObject);
Begin OpenConfigHelp(''); End;
Procedure btn_HelpEnter(Sender : TObject);
Begin Try btn_Help.Color := COLOR_BG_HOVER; Except End; End;
Procedure btn_HelpLeave(Sender : TObject);
Begin Try btn_Help.Color := COLOR_BG_ELEVATED; Except End; End;


{ A value format chosen on the Config tab is stored at once, so the server }
{ and a restart see it. Only SI takes a unit.                             }
Procedure ChooseValueFormat(Choice : String; UnitChoice : String);
Begin
    Try
        ValueFormat := Choice;
        ValueUnit := UnitChoice;
        StorePreferences(0);
        PaintValueFormat(0);
        mmo_Log.Lines.Insert(0, '      value format set to ' + Choice + ', unit '
            + UnitChoice);
    Except End;
End;

Procedure opt_FmtNoneClick(Sender : TObject);
Begin ChooseValueFormat('none', 'without'); End;

Procedure opt_FmtRkmClick(Sender : TObject);
Begin ChooseValueFormat('rkm', 'without'); End;

Procedure opt_FmtSiClick(Sender : TObject);
Begin ChooseValueFormat('si', 'without'); End;

Procedure opt_FmtSiUnitClick(Sender : TObject);
Begin ChooseValueFormat('si', 'with'); End;

{ An agent or view setting chosen on the Config tab, stored at once. }
Procedure ChooseAgentSetting(Setting : String; Choice : String);
Begin
    Try
        If Setting = 'edits' Then EditsMode := Choice
        Else If Setting = 'deleting' Then DeletingMode := Choice
        Else If Setting = 'closing' Then ClosingMode := Choice
        Else If Setting = 'ui_automation' Then UiAutomationMode := Choice
        Else If Setting = 'keep_in_view' Then KeepInViewMode := Choice
        Else If Setting = 'length_units' Then LengthUnits := Choice
        Else If Setting = 'dialogs' Then DialogMode := Choice
        Else If Setting = 'usage' Then UsageMode := Choice
        Else If Setting = 'routing' Then RoutingMode := Choice
        Else If Setting = 'basic_3d_models' Then Basic3dMode := Choice
        Else If Setting = 'altium_autorouter' Then AutorouterMode := Choice;
        StorePreferences(0);
        PaintAgentSettings(0);
        mmo_Log.Lines.Insert(0, '      ' + Setting + ' set to ' + Choice);
    Except End;
End;

Procedure opt_EditsAllowedClick(Sender : TObject);
Begin ChooseAgentSetting('edits', 'allowed'); End;

Procedure opt_EditsReadOnlyClick(Sender : TObject);
Begin ChooseAgentSetting('edits', 'readonly'); End;

Procedure opt_DeleteAllowedClick(Sender : TObject);
Begin ChooseAgentSetting('deleting', 'allowed'); End;

Procedure opt_DeleteRefusedClick(Sender : TObject);
Begin ChooseAgentSetting('deleting', 'refused'); End;

Procedure opt_CloseAllowedClick(Sender : TObject);
Begin ChooseAgentSetting('closing', 'allowed'); End;

Procedure opt_CloseRefusedClick(Sender : TObject);
Begin ChooseAgentSetting('closing', 'refused'); End;

Procedure opt_EcoAutoClick(Sender : TObject);
Begin ChooseAgentSetting('dialogs', 'auto'); End;

Procedure opt_EcoManualClick(Sender : TObject);
Begin ChooseAgentSetting('dialogs', 'manual'); End;

Procedure opt_AutoOnClick(Sender : TObject);
Begin ChooseAgentSetting('ui_automation', 'on'); End;

Procedure opt_AutoOffClick(Sender : TObject);
Begin ChooseAgentSetting('ui_automation', 'off'); End;

Procedure opt_ViewOffClick(Sender : TObject);
Begin ChooseAgentSetting('keep_in_view', 'off'); End;

Procedure opt_ViewOnClick(Sender : TObject);
Begin ChooseAgentSetting('keep_in_view', 'on'); End;

Procedure opt_UnitsMilClick(Sender : TObject);
Begin ChooseAgentSetting('length_units', 'mil'); End;

Procedure opt_UnitsMmClick(Sender : TObject);
Begin ChooseAgentSetting('length_units', 'mm'); End;

Procedure opt_UsageOffClick(Sender : TObject);
Begin ChooseAgentSetting('usage', 'off'); End;

Procedure opt_UsageOnClick(Sender : TObject);
Begin ChooseAgentSetting('usage', 'on'); End;

Procedure opt_RouteEnforcedClick(Sender : TObject);
Begin ChooseAgentSetting('routing', 'enforced'); End;

Procedure opt_RouteAdvisoryClick(Sender : TObject);
Begin ChooseAgentSetting('routing', 'advisory'); End;

Procedure opt_RouteOffClick(Sender : TObject);
Begin ChooseAgentSetting('routing', 'off'); End;

Procedure opt_AutorouterNotAllowedClick(Sender : TObject);
Begin ChooseAgentSetting('altium_autorouter', 'not_allowed'); End;

Procedure opt_AutorouterAllowedClick(Sender : TObject);
Begin ChooseAgentSetting('altium_autorouter', 'allowed'); End;

Procedure opt_Basic3dNotAllowedClick(Sender : TObject);
Begin ChooseAgentSetting('basic_3d_models', 'not_allowed'); End;

Procedure opt_Basic3dAllowedClick(Sender : TObject);
Begin ChooseAgentSetting('basic_3d_models', 'allowed'); End;

{ A check switched on or off on the Config tab, stored at once. }
Procedure ChooseCheck(CheckName : String; TurnOn : Boolean);
Var
    Rest, Item, Kept : String;
    P : Integer;
Begin
    Try
        Kept := '';
        Rest := ChecksOff;
        While Rest <> '' Do
        Begin
            P := Pos(',', Rest);
            If P = 0 Then
            Begin
                Item := Rest;
                Rest := '';
            End
            Else
            Begin
                Item := Copy(Rest, 1, P - 1);
                Rest := Copy(Rest, P + 1, Length(Rest));
            End;
            If (Item <> '') And (Item <> CheckName) Then
            Begin
                If Kept <> '' Then Kept := Kept + ',';
                Kept := Kept + Item;
            End;
        End;
        If Not TurnOn Then
        Begin
            If Kept <> '' Then Kept := Kept + ',';
            Kept := Kept + CheckName;
        End;
        ChecksOff := Kept;
        StorePreferences(0);
        PaintAgentSettings(0);
        If TurnOn Then
            mmo_Log.Lines.Insert(0, '      check ' + CheckName + ' on')
        Else
            mmo_Log.Lines.Insert(0, '      check ' + CheckName + ' off');
    Except End;
End;

Procedure opt_ChkFpOnClick(Sender : TObject);
Begin ChooseCheck('footprint_drawing', True); End;

Procedure opt_ChkFpOffClick(Sender : TObject);
Begin ChooseCheck('footprint_drawing', False); End;

Procedure opt_ChkSymOnClick(Sender : TObject);
Begin ChooseCheck('symbol_pins', True); End;

Procedure opt_ChkSymOffClick(Sender : TObject);
Begin ChooseCheck('symbol_pins', False); End;

Procedure opt_ChkPadOnClick(Sender : TObject);
Begin ChooseCheck('pins_pads', True); End;

Procedure opt_ChkPadOffClick(Sender : TObject);
Begin ChooseCheck('pins_pads', False); End;

Procedure opt_ChkBodyOnClick(Sender : TObject);
Begin ChooseCheck('model_body', True); End;

Procedure opt_ChkBodyOffClick(Sender : TObject);
Begin ChooseCheck('model_body', False); End;

Procedure opt_ChkSpiceOnClick(Sender : TObject);
Begin ChooseCheck('spice_model', True); End;

Procedure opt_ChkSpiceOffClick(Sender : TObject);
Begin ChooseCheck('spice_model', False); End;

Procedure opt_ChkFabOnClick(Sender : TObject);
Begin ChooseCheck('fab_export', True); End;

Procedure opt_ChkFabOffClick(Sender : TObject);
Begin ChooseCheck('fab_export', False); End;


{ ============================================================================ }
{ THE PUMP                                                                     }
{                                                                              }
{ Dispatch runs on tmr_Poll, declared in StatusForm.dfm. It lives in THIS unit }
{ and not in Dispatcher.pas for a measured reason: Altium resolves a form's    }
{ event handler only within the unit that owns the form, and a handler defined }
{ elsewhere never fires and never complains. A control timer in the form's own }
{ unit fired 17 times in the same run where the cross-unit one fired zero.     }
{ Everything the tick touches therefore has to be reachable from here, which   }
{ is why ProcessCommand and ProcessSingleRequest moved out of Dispatcher.pas.  }
{                                                                              }
{ The timer also only ticks while its form is VISIBLE: hiding the form         }
{ suspends it (measured, one tick then nothing, on two runs) and re-showing    }
{ resumes it. So the pump is tied to the dashboard being on screen, and        }
{ HideStatusForm is only ever called when the session is ending.               }
{ ============================================================================ }

Const
    { How many queued requests one tick will dispatch before yielding. The old }
    { blocking loop handled one request per 10 ms sleep; a timer's real floor  }
    { is coarser (~16 ms), so a burst would otherwise pay that floor once per  }
    { request. Draining absorbs the burst instead. Bounded rather than         }
    { "until empty" so a client that writes requests faster than they are      }
    { served can still never starve the UI.                                     }
    PUMP_DRAIN_MAX = 32;

Var
    { Dashboard counters, moved here with the dispatch code. }
    StatusStartTick      : Cardinal;
    StatusRequestCount   : Integer;
    StatusLastCommand    : String;
    StatusTotalAltiumMs  : Cardinal;

    { Pump state. All of these were LOCALS of the old blocking StartMCPServer, }
    { which could keep them on its stack because it never returned. A tick     }
    { returns between polls, so they have to outlive it.                       }
    PumpStopPath         : String;
    PumpIdleCount        : Integer;
    PumpLastActivityMs   : Cardinal;
    PumpInterval         : Integer;
    PumpInTick           : Boolean;
    PumpFinalised        : Boolean;
    { True when the session is ending because ALTIUM is closing, as
      opposed to Detach, the stop file, the stop command or auto-shutdown.
      The difference decides how much teardown is safe to attempt. }
    PumpQuitting         : Boolean;
    { Set by the first tick, which logs _tick_first. A session that logs  }
    { _session_start and never _tick_first armed a timer that never ran.  }
    PumpTicked           : Boolean;
    { Set once a Win32 WM_COMMAND wake hits btn_WakeClick. While True,    }
    { tmr_Poll stays at PollIntervalWatchdogMs instead of high-frequency  }
    { 10/30 ms polling, avoiding Altium DelphiScript timer re-entry heap  }
    { growth (~2 KB/tick measured on AD 26.1.1.7).                        }
    PumpWakeSeen         : Boolean;
    { Set if btn_WakeClick fires while PumpInTick is True, so the active  }
    { tick re-checks the queue before leaving the guard.                  }
    PumpWakeMissed       : Boolean;
    { True while btn_WakeClick runs the tick. A request found by the timer }
    { alone came from a client that does not wake the loop (an older one), }
    { so the loop goes back to polling at the active rate until a wake.   }
    PumpWokenTick        : Boolean;
    PumpLastStatsTick    : Cardinal;


{ UnitStamp_StatusForm - which build of StatusForm.pas Altium compiled; 'dev' here. }
{ install-scripts writes the hash of this file into the deployed copy. }
Function UnitStamp_StatusForm(Dummy : Integer) : String;
Begin
    Result := 'dev';
End;

{ UnitStampsResponse - every unit's stamp, so app_ping can name a unit that   }
{ Altium is still running an older compile of. One version constant cannot:  }
{ a unit that fails to compile keeps serving its previous image while         }
{ Main.pas reads new.                                                         }
Function UnitStampsResponse(RequestId : String) : String;
Begin
    Result := BuildSuccessResponse(RequestId,
        '{"Main":"' + UnitStamp_Main(0) + '"'
        + ',"Utils":"' + UnitStamp_Utils(0) + '"'
        + ',"Application":"' + UnitStamp_Application(0) + '"'
        + ',"Project":"' + UnitStamp_Project(0) + '"'
        + ',"Library":"' + UnitStamp_Library(0) + '"'
        + ',"PCBGeneric":"' + UnitStamp_PCBGeneric(0) + '"'
        + ',"PCB":"' + UnitStamp_PCB(0) + '"'
        + ',"Generic":"' + UnitStamp_Generic(0) + '"'
        + ',"RowsCore":"' + UnitStamp_RowsCore(0) + '"'
        + ',"RowsPcbLib":"' + UnitStamp_RowsPcbLib(0) + '"'
        + ',"RowsPcbLibMore":"' + UnitStamp_RowsPcbLibMore(0) + '"'
        + ',"RowsPcb":"' + UnitStamp_RowsPcb(0) + '"'
        + ',"RowsPadVia":"' + UnitStamp_RowsPadVia(0) + '"'
        + ',"RowsSchLib":"' + UnitStamp_RowsSchLib(0) + '"'
        + ',"RowsSchGraph":"' + UnitStamp_RowsSchGraph(0) + '"'
        + ',"RowsCreate":"' + UnitStamp_RowsCreate(0) + '"'
        + ',"AnnotationMatrix":"' + UnitStamp_AnnotationMatrix(0) + '"'
        + ',"Rows":"' + UnitStamp_Rows(0) + '"'
        + ',"Audit":"' + UnitStamp_Audit(0) + '"'
        + ',"StatusForm":"' + UnitStamp_StatusForm(0) + '"}');
End;

{ The reply names the board it came from when GetPCBBoardAnywhere answered  }
{ from one that was not focused: with a library or a sheet in front, a      }
{ board found by walking the projects looks exactly like the one the caller }
{ meant. Only a success whose data is an object is touched.                 }
Function BoardFallbackNote(Response : String) : String;
Var
    Marker, Added, Front : String;
    P : Integer;
Begin
    Result := Response;
    If BoardFallbackPath = '' Then Exit;
    Marker := '"success":true,"data":' + Chr(123);
    P := Pos(Marker, Response);
    If P = 0 Then Exit;
    P := P + Length(Marker);
    Front := BoardFallbackFrom;
    If Front = '' Then Front := 'no document';
    Added := '"board_used":"' + EscapeJsonString(BoardFallbackPath) + '"'
        + ',"board_note":"No board was focused (' + EscapeJsonString(Front)
        + ' in front), so this used ' + EscapeJsonString(ExtractFileName(BoardFallbackPath))
        + ', the one board of the open projects it could mean."';
    If Copy(Response, P, 1) <> Chr(125) Then Added := Added + ',';
    Result := Copy(Response, 1, P - 1) + Added + Copy(Response, P, Length(Response));
End;

{ SavingRefusal - with the Saving switch off, the error for a command whose  }
{ whole job is writing a file, or whose close would drop unsaved edits. ''  }
{ when the command may run. Commands that only save on the side still run: }
{ SaveHeldBack stops their writes and SavingNote reports them.             }
Function SavingRefusal(Command : String; Params : String; RequestId : String) : String;
Var
    Named : String;
Begin
    Result := '';
    If Not SavingOff Then Exit;
    If (Command = 'application.save_all') Or (Command = 'project.save_all')
        Or (Command = 'application.save_document') Or (Command = 'project.save') Then
    Begin
        Result := SavingOffError(RequestId, 'This command saves documents.');
        Exit;
    End;
    If (Command = 'application.create_document') Or (Command = 'generic.add_sheet') Then
    Begin
        Result := SavingOffError(RequestId, 'A new document is created by writing its file.');
        Exit;
    End;
    If Command = 'project.rename_document' Then
    Begin
        Result := SavingOffError(RequestId, 'A rename is made by saving the document under its new name.');
        Exit;
    End;
    If (Command = 'pcb.make_library') Or (Command = 'pcb.make_pad_via_library') Then
    Begin
        Result := SavingOffError(RequestId, 'The library is made by writing a new file.');
        Exit;
    End;
    If (Command = 'pcb.save_copy_as')
        And (LowerCase(ExtractJsonValue(Params, 'check_only')) <> 'true') Then
    Begin
        Result := SavingOffError(RequestId, 'A copy is made by saving the board to a new file.');
        Exit;
    End;
    If (Command = 'generic.simcfg_document')
        And (LowerCase(ExtractJsonValue(Params, 'action')) = 'save') Then
    Begin
        Result := SavingOffError(RequestId, 'This saves the simulation settings file.');
        Exit;
    End;
    If (Command = 'project.close') And (ExtractJsonValue(Params, 'save') <> 'false') Then
    Begin
        Result := SavingOffError(RequestId, 'Closing with save writes the project first; '
            + 'pass save=false to close without saving. Nothing was closed.');
        Exit;
    End;
    If Command = 'application.execute_menu' Then
    Begin
        If Pos('SAVE', UpperCase(ExtractJsonValue(Params, 'menu_path'))) > 0 Then
            Result := SavingOffError(RequestId, 'This menu item saves.');
        Exit;
    End;
    If (Command = 'application.run_process') Or (Command = 'generic.run_process') Then
    Begin
        Named := ExtractJsonValue(Params, 'process_name') + ExtractJsonValue(Params, 'process');
        If Pos('SAVE', UpperCase(Named)) > 0 Then
            Result := SavingOffError(RequestId, 'The process ' + Named + ' saves.');
    End;
End;

{ SavingNote - a command that edited a document while saving was off says  }
{ what it did not write: the edit is in Altium and nowhere on disk. Only a }
{ success whose data is an object is touched, as in BoardFallbackNote.      }
Function SavingNote(Response : String) : String;
Var
    Marker, Added, Names, Rest, Name : String;
    P, Bar : Integer;
Begin
    Result := Response;
    If SavesHeld = 0 Then Exit;
    Marker := '"success":true,"data":' + Chr(123);
    P := Pos(Marker, Response);
    If P = 0 Then Exit;
    P := P + Length(Marker);
    Names := '';
    Rest := HeldFiles;
    While Rest <> '' Do
    Begin
        Bar := Pos('|', Rest);
        If Bar = 0 Then
        Begin
            Name := Rest;
            Rest := '';
        End
        Else
        Begin
            Name := Copy(Rest, 1, Bar - 1);
            Rest := Copy(Rest, Bar + 1, Length(Rest));
        End;
        If Names <> '' Then Names := Names + ',';
        Names := Names + '"' + EscapeJsonString(Name) + '"';
    End;
    Added := '"saving_off":true,"not_saved":[' + Names + ']'
        + ',"saving_note":"Saving is switched off on the bridge dashboard, so '
        + 'these were not written. The edits are in Altium only."';
    If Copy(Response, P, 1) <> Chr(125) Then Added := Added + ',';
    Result := Copy(Response, 1, P - 1) + Added + Copy(Response, P, Length(Response));
End;

{ ReadOnlyNote - names the files this command did not write because they are }
{ marked read-only on disk. See ReadOnlyHeld.                               }
Function ReadOnlyNote(Response : String) : String;
Var
    Marker, Added : String;
    P : Integer;
Begin
    Result := Response;
    If ReadOnlyFiles = '' Then Exit;
    Marker := '"success":true,"data":' + Chr(123);
    P := Pos(Marker, Response);
    If P = 0 Then Exit;
    P := P + Length(Marker);
    Added := '"read_only_not_saved":' + PipePathsToJsonArray(ReadOnlyFiles)
        + ',"read_only_unsaved":' + IntToStr(ReadOnlyUnsaved)
        + ',"read_only_note":"These files are marked read-only on disk, so '
        + 'they were not written. read_only_unsaved of them hold edits that '
        + 'are in Altium only: check the file out or clear its read-only '
        + 'attribute, then save again."';
    If Copy(Response, P, 1) <> Chr(125) Then Added := Added + ',';
    Result := Copy(Response, 1, P - 1) + Added + Copy(Response, P, Length(Response));
End;

{..............................................................................}
{ Per-request state, set back to its starting value in one place.             }
{                                                                              }
{ The unit-level variables below describe ONE request or one item of a bulk  }
{ call. Each is reset here and nowhere else at the start of its run, so a     }
{ variable added later is listed here or it carries over into the next        }
{ request. Session-lifetime variables (the pump, the dashboard, the config,   }
{ the save pass, the JSON index) are not reset; the test that pins this list  }
{ names them.                                                                 }
{                                                                              }
{ Not here: the next-step note and the last error, which the pump clears      }
{ before it restores the session's document, because that step can note one. }
{..............................................................................}
Procedure ResetItemState(Dummy : Integer);
Begin
    SheetsSeen := 0;
    SheetsSkipped := 0;
    WritesFailed := 0;
    WritesFailedAt := '';
    LibScopeName := '';
    LibScopePart := 0;
    BoardFallbackPath := '';
    BoardFallbackFrom := '';
    BoardMissWhy := '';
    SavesHeld := 0;
    HeldFiles := '';
    ReadOnlyFiles := '';
    ReadOnlyUnsaved := 0;
End;

Procedure ResetRequestState(Dummy : Integer);
Begin
    PcbEditDepth := 0;
    SchEditOpen := '|';
    SchBulkHold := False;
    { the rows stage profile (RowsProfStart turns it on per request) }
    RowsProfOn := False;
    RowsProfText := '';
    RowsProfTick := 0;
    RowsProfStartTick := 0;
    ResetPropertyDiag(0);
    ResetItemState(0);
End;

Function ProcessOne(Command : String; Params : String; RequestId : String) : String;
Var
    Category, Action : String;
    DotPos : Integer;
Begin
    DotPos := Pos('.', Command);
    If DotPos > 0 Then
    Begin
        Category := Copy(Command, 1, DotPos - 1);
        Action := Copy(Command, DotPos + 1, Length(Command));
    End
    Else
    Begin
        Category := Command;
        Action := '';
    End;

    { Answered here, after every unit it asks, rather than in Application.pas. }
    If Command = 'application.get_unit_stamps' Then
    Begin
        Result := UnitStampsResponse(RequestId);
        Exit;
    End;

    ResetItemState(0);
    NoteOpenProjects(0);
    Result := SavingRefusal(Command, Params, RequestId);
    If Result <> '' Then Exit;
    Case Category Of
        'application': Result := HandleApplicationCommand(Action, Params, RequestId);
        'project':     Result := HandleProjectCommand(Action, Params, RequestId);
        'library':     Result := HandleLibraryCommand(Action, Params, RequestId);
        'generic':     Result := HandleGenericCommand(Action, Params, RequestId);
        'pcb':         Result := HandlePCBCommand(Action, Params, RequestId);
        'audit':       Result := HandleAuditCommand(Action, Params, RequestId);
        'rows':        Result := HandleRowsCommand(Action, Params, RequestId);
        'annotation_matrix': Result := HandleAnnotationMatrixCommand(Action, Params, RequestId);
    Else
        Result := BuildErrorResponse(RequestId, 'UNKNOWN_COMMAND',
            'Unknown command category: ' + Category +
            '. Use generic.* for object operations, pcb.* for PCB-specific ' +
            'commands, or audit.* for design-lint checks.');
    End;
    Result := SheetCoverage(Result);
    Result := WriteFailures(Result);
    Result := BoardFallbackNote(Result);
    Result := SavingNote(Result);
    Result := ReadOnlyNote(Result);
End;

{..............................................................................}
{ Whether one item's reply is a failure. Every reply starts with its           }
{ protocol_version, id and success keys, in that order, so the first success   }
{ key is the envelope's own and not one inside its data.                       }
{..............................................................................}

Function ReplyFailed(Reply : String) : Boolean;
Var
    P : Integer;
Begin
    P := Pos('"success":', Reply);
    Result := (P = 0) Or (Copy(Reply, P + 10, 5) = 'false');
End;

{..............................................................................}
{ A bulk call: the params carry bulk_count and the items as bulk_item_0 to     }
{ bulk_item_<count-1>, each the parameters one call of the command takes. The  }
{ items run through ProcessOne in order inside ONE board edit, and the edits   }
{ on one schematic join up, so a bulk call is one undo step per document.      }
{ Every item's reply comes back whole, in order,                               }
{ under "items". The run stops at the first failed item unless bulk_continue   }
{ is true, and the items after it are reported as skipped.                     }
{..............................................................................}

Function ProcessBulk(Command : String; Params : String; RequestId : String) : String;
Var
    Count, I, Ran, Failed, Skipped, Depth : Integer;
    ItemParams, ItemReply, Replies, Category, SchOpen : String;
    KeepGoing, Stopped, OnBoard : Boolean;
Begin
    Count := StrToIntDef(ExtractJsonValue(Params, 'bulk_count'), 0);
    If Count <= 0 Then
    Begin
        Result := BuildErrorResponse(RequestId, 'INVALID_PARAMETER',
            'bulk_count must be a positive number of items.');
        Exit;
    End;
    If Copy(Command, 1, 12) = 'application.' Then
    Begin
        Result := BuildErrorResponse(RequestId, 'INVALID_PARAMETER',
            Command + ' runs once per call and takes no items.');
        Exit;
    End;
    KeepGoing := LowerCase(ExtractJsonValue(Params, 'bulk_continue')) = 'true';
    { Board, footprint library and object commands edit through PCBServer, }
    { so their items share one board edit.                                 }
    Category := Copy(Command, 1, Pos('.', Command) - 1);
    OnBoard := ((Category = 'pcb') Or (Category = 'generic')
        Or (Category = 'library')) And (PCBServer <> Nil);

    Replies := '';
    Ran := 0;
    Failed := 0;
    Skipped := 0;
    Stopped := False;
    If OnBoard Then PcbBeginEdit(0);
    { Schematic edits name their document, so they are joined as they }
    { come: see SchBeginEdit.                                         }
    SchBulkHold := True;
    Try
        For I := 0 To Count - 1 Do
        Begin
            If Replies <> '' Then Replies := Replies + ',';
            If Stopped Then
            Begin
                Replies := Replies + '{"success":false,"skipped":true}';
                Skipped := Skipped + 1;
                Continue;
            End;
            ItemParams := ExtractJsonValue(Params, 'bulk_item_' + IntToStr(I));
            If ItemParams = '' Then ItemParams := '{}';
            { A handler that exits before ending its edit leaves the count  }
            { up; one that ends an edit twice takes it to zero, and that    }
            { closed the shared edit, so it is opened again. Either way the }
            { next item finds the depth as this one did.                    }
            Depth := PcbEditDepth;
            SchOpen := SchEditOpen;
            ItemReply := ProcessOne(Command, ItemParams, RequestId);
            If OnBoard And (Depth > 0) And (PcbEditDepth <= 0) Then
                PCBServer.PreProcess;
            PcbEditDepth := Depth;
            SchEditOpen := SchOpen;
            Ran := Ran + 1;
            If ReplyFailed(ItemReply) Then
            Begin
                Failed := Failed + 1;
                If Not KeepGoing Then Stopped := True;
            End;
            Replies := Replies + ItemReply;
        End;
    Finally
        If OnBoard Then PcbEndEdit(0);
        SchBulkHold := False;
        SchReleaseHeld(0);
    End;

    Result := BuildSuccessResponse(RequestId,
        '{"bulk":true,"count":' + IntToStr(Count)
        + ',"ran":' + IntToStr(Ran)
        + ',"failed":' + IntToStr(Failed)
        + ',"skipped":' + IntToStr(Skipped)
        + ',"items":[' + Replies + ']}');
End;

Function ProcessCommand(Command : String; Params : String; RequestId : String) : String;
Begin
    { A handler that crashed mid-edit leaves the edit count up, and every   }
    { later edit would then skip PreProcess. Each request starts clean.     }
    ResetRequestState(0);
    SchReleaseHeld(0);
    If ExtractJsonValue(Params, 'bulk_count') <> '' Then
        Result := ProcessBulk(Command, Params, RequestId)
    Else
        Result := ProcessOne(Command, Params, RequestId);
End;

{..............................................................................}
{ Process a single request if one exists. Returns True iff a request was found.}
{                                                                                }
{ The dispatcher scans for any request_*.json file in the workspace, extracts  }
{ the ID from the filename, reads and deletes the request, dispatches, and    }
{ writes response_<id>.json. The handler returns the JSON envelope as a       }
{ String; the dispatcher writes the file. Handlers that previously bypassed    }
{ the dispatcher's write via the ResponseAlreadyWritten flag have all been     }
{ migrated to the standard pattern.                                            }
{..............................................................................}

{..............................................................................}
{ CommandIsReadOnly - whether a command leaves the design untouched.           }
{                                                                              }
{ Used for ONE thing: deciding whether the compiled-netlist cache survives a   }
{ command. SmartCompile skips DM_Compile for COMPILE_CACHE_TTL_MS when the     }
{ project reports no dirty documents, and InvalidateCompileCache existed but   }
{ was never called from anywhere, so a write followed within that window by a  }
{ connectivity read handed back the netlist from BEFORE the write. Whether it  }
{ did depended on whether that particular handler happened to dirty the        }
{ document, which is not uniform: many go through ProcessControl, which marks  }
{ the document modified, and others assign through SetState_ and do not.       }
{                                                                              }
{ THE UNKNOWN CASE COUNTS AS A WRITE. Only the prefixes below are treated as   }
{ leaving the design alone, so a command this list has never heard of, and     }
{ every command added later, invalidates. An unnecessary invalidation costs    }
{ one recompile; a missed one returns connectivity that predates the edit.     }
{..............................................................................}

Function ActionHasPrefix(Verb : String; Prefix : String) : Boolean;
Begin
    Result := Copy(Verb, 1, Length(Prefix)) = Prefix;
End;

{ BEGIN COMMAND RULES, generated from safety.py: edit the Python. }

{ The verb of a command: lower case, after the first dot. }
Function CommandVerb(Command : String) : String;
Var
    Verb : String;
Begin
    Verb := LowerCase(Trim(Command));
    If Pos('.', Verb) > 0 Then Verb := Copy(Verb, Pos('.', Verb) + 1, Length(Verb));
    Result := Verb;
End;

Function CommandIsReadOnly(Command : String) : Boolean;
Var
    Verb : String;
Begin
    Verb := CommandVerb(Command);
    Result := ActionHasPrefix(Verb, 'get_')
        Or ActionHasPrefix(Verb, 'list_')
        Or ActionHasPrefix(Verb, 'query')
        Or ActionHasPrefix(Verb, 'read_')
        Or ActionHasPrefix(Verb, 'find_')
        Or ActionHasPrefix(Verb, 'count')
        Or ActionHasPrefix(Verb, 'audit_')
        Or ActionHasPrefix(Verb, 'check_')
        Or ActionHasPrefix(Verb, 'calc_')
        Or ActionHasPrefix(Verb, 'export_')
        Or ActionHasPrefix(Verb, 'render_')
        Or ActionHasPrefix(Verb, 'probe_')
        Or ActionHasPrefix(Verb, 'inspect_')
        Or ActionHasPrefix(Verb, 'diff_')
        Or ActionHasPrefix(Verb, 'compare_')
        Or (Verb = 'ping')
        Or (Verb = 'layer_info')
        Or (Verb = 'pick')
        Or (Verb = 'format_value');
End;

Function CommandDeletes(Command : String; Params : String) : Boolean;
Var
    Verb, Op : String;
Begin
    Verb := CommandVerb(Command);
    Op := LowerCase(Trim(ExtractJsonValue(Params, 'action')));
    Result := ActionHasPrefix(Verb, 'delete_')
        Or ActionHasPrefix(Verb, 'remove_')
        Or (Verb = 'batch_delete')
        Or (Verb = 'unroute')
        Or (ActionHasPrefix(Verb, 'clear_') And (Pos('source', Verb) > 0))
        Or (Op = 'delete')
        Or (Op = 'remove');
End;

Function CommandCloses(Command : String) : Boolean;
Var
    Cmd : String;
Begin
    Cmd := LowerCase(Trim(Command));
    Result := (Cmd = 'application.close_document')
        Or (Cmd = 'project.close');
End;

{ A read, or a command that only brings a document forward or moves the }
{ view: it neither claims a document nor is refused one (OwnerRefusal). }
Function CommandOnlyLooks(Command : String) : Boolean;
Var
    Verb : String;
Begin
    Verb := CommandVerb(Command);
    Result := CommandIsReadOnly(Command)
        Or (Verb = 'focus_board')
        Or (Verb = 'set_active_document')
        Or (Verb = 'cockpit_state')
        Or (Verb = 'zoom')
        Or (Verb = 'switch_view')
        Or (Verb = 'refresh_document')
        Or (Verb = 'highlight_net')
        Or (Verb = 'clear_highlights')
        Or (Verb = 'layer_view')
        Or (Verb = 'document_owners')
        Or (Verb = 'claim_document')
        Or (Verb = 'release_document')
        Or (Verb = 'open')
        Or (Verb = 'acknowledge_lost')
        Or (Verb = 'set_active_project');
End;

{ A command that leaves the content of every open document as it was: }
{ the bridge's edited record is not marked for it (EdAfterCommand).   }
Function CommandLeavesDocuments(Command : String; Params : String) : Boolean;
Var
    Verb, Op, Proc : String;
Begin
    Verb := CommandVerb(Command);
    Op := LowerCase(Trim(ExtractJsonValue(Params, 'action')));
    Proc := '';
    If Verb = 'run_process' Then
    Begin
        Proc := LowerCase(Trim(ExtractJsonValue(Params, 'process')));
        If Proc = '' Then Proc := LowerCase(Trim(ExtractJsonValue(Params, 'process_name')));
        If Pos(':', Proc) > 0 Then Proc := Copy(Proc, Pos(':', Proc) + 1, Length(Proc));
        If Proc = '' Then Proc := '?';
    End;
    Result := CommandOnlyLooks(Command)
        Or ActionHasPrefix(Verb, 'save')
        Or ActionHasPrefix(Verb, 'close')
        Or ActionHasPrefix(Verb, 'select')
        Or ActionHasPrefix(Verb, 'deselect')
        Or ActionHasPrefix(Verb, 'install_')
        Or ActionHasPrefix(Verb, 'uninstall_')
        Or ActionHasPrefix(Verb, 'reload_')
        Or ActionHasPrefix(Verb, 'measure_')
        Or ActionHasPrefix(Verb, 'zoom')
        Or ActionHasPrefix(Verb, 'run_outjob')
        Or (Verb = 'autosave')
        Or (Verb = 'stop_server')
        Or (Verb = 'exit_active_command')
        Or (Verb = 'compile')
        Or (Verb = 'force_recompile')
        Or (Verb = 'cross_probe')
        Or (Verb = 'run_erc')
        Or (Verb = 'run_drc')
        Or (Verb = 'generate_output')
        Or (Verb = 'footprint_export')
        Or (Verb = 'extract_intlib')
        Or (Verb = 'search')
        Or (Verb = 'library_lookup')
        Or (Verb = 'dashboard_snapshot')
        Or (Verb = 'output_panel')
        Or (Verb = 'explain_pin')
        Or (Verb = 'crossref_net')
        Or (Verb = 'run_simulation')
        Or (Verb = 'run_spice_deck')
        Or (Verb = 'diag_workspace')
        Or (Verb = 'set_current_component')
        Or (Verb = 'set_current_footprint')
        Or (Verb = 'rewrite_file')
        Or (Verb = 'load_project_sheets')
        Or (Verb = 'add_document')
        Or (Verb = 'remove_document')
        Or (Verb = 'create_document')
        Or (Verb = 'rename_document')
        Or (Verb = 'file_info')
        Or (Verb = 'pour_outline')
        Or (Verb = 'pours_at')
        Or (Verb = 'pour_copper')
        Or (Verb = 'object_outline')
        Or (Verb = 'part_outlines')
        Or (Verb = 'net_figures')
        Or (Verb = 'connected_copper')
        Or (Verb = 'special_strings')
        Or (Verb = 'rule_scope_check')
        Or (Verb = 'copper_layers')
        Or (Verb = 'dump_free_primitives')
        Or (Verb = 'vcs_binding')
        Or (Verb = 'project_setup')
        Or (Verb = 'step_options')
        Or (Verb = 'editor_options')
        Or (Verb = 'sch_editor_options')
        Or (Verb = 'polygon_repour_mode')
        Or (Verb = 'view')
        Or (Op = 'get')
        Or (Op = 'list')
        Or (Op = 'read')
        Or (Op = 'status')
        Or ActionHasPrefix(Proc, 'openobject')
        Or ActionHasPrefix(Proc, 'saveobject')
        Or ActionHasPrefix(Proc, 'closeobject')
        Or ActionHasPrefix(Proc, 'saveall')
        Or ActionHasPrefix(Proc, 'zoom')
        Or ActionHasPrefix(Proc, 'jump')
        Or ActionHasPrefix(Proc, 'select')
        Or ActionHasPrefix(Proc, 'deselect')
        Or ActionHasPrefix(Proc, 'gotolibrarycomponent')
        Or ActionHasPrefix(Proc, 'firstcomponent')
        Or ActionHasPrefix(Proc, 'nextcomponent')
        Or ActionHasPrefix(Proc, 'lastcomponent')
        Or ActionHasPrefix(Proc, 'previouscomponent')
        Or ActionHasPrefix(Proc, 'setcurrentlayer')
        Or ActionHasPrefix(Proc, 'managelayersets')
        Or ActionHasPrefix(Proc, 'changeviewconfiguration')
        Or ActionHasPrefix(Proc, 'togglecomponentdisplaymode');
End;

{ END COMMAND RULES }

{ The document a write acts on: the first path the command names, else the  }
{ document in front (FOCUS). Every name a tool gives its document is read:  }
{ a command that named its document as project_path or library_path used   }
{ to be checked against the focused document instead, so a session was     }
{ refused because of a document another session had left in front.         }
{ A doc: scope names the document too. The project comes last: a sheet or  }
{ board named beside it is the narrower target.                             }
Function CommandTarget(Params : String; Focus : String) : String;
Var
    Scope : String;
Begin
    { The document Ensure put in front (#428) is the narrowest name of all. }
    Result := ExtractJsonValue(Params, 'target_document');
    If Result = '' Then Result := ExtractJsonValue(Params, 'board_path');
    If Result = '' Then Result := ExtractJsonValue(Params, 'expect_file');
    If Result = '' Then Result := ExtractJsonValue(Params, 'file_path');
    If Result = '' Then Result := ExtractJsonValue(Params, 'library_path');
    If Result = '' Then Result := ExtractJsonValue(Params, 'sheet_path');
    If Result = '' Then Result := ExtractJsonValue(Params, 'document_path');
    If Result = '' Then Result := ExtractJsonValue(Params, 'outjob_path');
    If Result = '' Then
    Begin
        Scope := ExtractJsonValue(Params, 'scope');
        If LowerCase(Copy(Scope, 1, 4)) = 'doc:' Then
            Result := Copy(Scope, 5, Length(Scope));
    End;
    If Result = '' Then Result := ExtractJsonValue(Params, 'project_path');
    If Result = '' Then Result := Focus;
End;

{..............................................................................}
{ THE BRIDGE'S UNSAVED RECORD, the dispatcher's side (EdRecord in Main.pas).  }
{ Handlers note what they edited however they name it (NoteDocEdited); here   }
{ each note becomes the full path of the file, never a bare name's first     }
{ match: two projects may each hold a PCB.PcbDoc. And a command that edits   }
{ but whose handler noted nothing still marks the document it acted on, so   }
{ no handler has to remember to.                                             }
{..............................................................................}

{ The full path of the document in front: the client's own document, whose }
{ FileName is a full path even outside every project (DM_FullPath is then  }
{ a bare name).                                                            }
Function EdFrontPath(Dummy : Integer) : String;
Var
    View : IServerDocumentView;
    Doc : IServerDocument;
Begin
    Result := '';
    { On AD 20 IServerDocument.FileName does not exist: asking it raised
      "Undeclared identifier: FileName" here (measured AD 20.0.13,
      2026-12-16, the line the error box pointed at) and stopped the loop.
      ServerDocHasFileName skips the read; the focused-document line below
      answers on every version. }
    If ServerDocHasFileName(0) Then
    Begin
        Try
            View := Client.CurrentView;
            If View <> Nil Then
            Begin
                Doc := View.OwnerDocument;
                If Doc <> Nil Then Result := Doc.FileName;
            End;
        Except
            Result := '';
        End;
    End;
    If Not EdLooksFull(Result) Then Result := EdOpenFullPath(CurrentFocusedDocPath(0));
End;

{ The projects holding PATH, '|'-joined .PrjPcb paths. A project file is  }
{ held by itself; a document outside every project by none.               }
Function EdProjectsOf(Path : String) : String;
Var
    Workspace : IWorkspace;
    Proj : IProject;
    Doc : IDocument;
    I, J : Integer;
    Want, Have, ProjPath : String;
    Held : Boolean;
Begin
    Result := '';
    Want := EdKey(Path);
    If Want = '' Then Exit;
    Workspace := Nil;
    Try Workspace := GetWorkspace; Except Workspace := Nil; End;
    If Workspace = Nil Then Exit;
    For I := 0 To Workspace.DM_ProjectCount - 1 Do
    Begin
        Proj := Nil;
        Try Proj := Workspace.DM_Projects(I); Except Proj := Nil; End;
        If Proj <> Nil Then
        Begin
            ProjPath := '';
            Try ProjPath := Proj.DM_ProjectFullPath; Except ProjPath := ''; End;
            Held := EdKey(ProjPath) = Want;
            J := 0;
            While (Not Held) And (J < Proj.DM_LogicalDocumentCount) Do
            Begin
                Doc := Nil;
                Try Doc := Proj.DM_LogicalDocuments(J); Except Doc := Nil; End;
                If Doc <> Nil Then
                Begin
                    Have := '';
                    Try Have := Doc.DM_FullPath; Except Have := ''; End;
                    If EdKey(Have) = Want Then Held := True;
                End;
                Inc(J);
            End;
            If Held And (ProjPath <> '') Then
            Begin
                If Result <> '' Then Result := Result + '|';
                Result := Result + ProjPath;
            End;
        End;
    End;
End;

{ LIST ('|'-joined paths) with PATH added, unless it is there already. }
Function EdAddPath(List : String; Path : String) : String;
Begin
    Result := List;
    If Path = '' Then Exit;
    If Pos('|' + EdKey(Path) + '|', '|' + EdKey(List) + '|') > 0 Then Exit;
    If Result <> '' Then Result := Result + '|';
    Result := Result + Path;
End;

{ The full path(s) behind a path as a handler noted it. A full path is    }
{ itself. A bare name is looked up inside the project the command names,  }
{ then inside the projects holding the document in front, then among      }
{ every open document; a name alone never picks one file by order.       }
{ '|'-joined, '' when no open file has it.                                }
Function EdResolve(Raw : String; Params : String; Front : String) : String;
Var
    Workspace : IWorkspace;
    Proj : IProject;
    Doc : IDocument;
    Name, ProjPath, Holders, Hit, Full : String;
    I, J, N : Integer;
Begin
    Result := '';
    If Raw = '' Then Exit;
    If EdLooksFull(Raw) Then
    Begin
        Result := StringReplace(Raw, '/', '\', -1);
        Exit;
    End;
    Name := UpperCase(ExtractFileName(Raw));
    Workspace := Nil;
    Try Workspace := GetWorkspace; Except Workspace := Nil; End;
    If Workspace = Nil Then Exit;
    ProjPath := ExtractJsonValue(Params, 'project_path');
    If ProjPath <> '' Then
    Begin
        Proj := OpenProjectAt(Workspace, ProjPath);
        Hit := OnlyDistinctPath(DocPathsNamedIn(Proj, Name, ''));
        If Hit <> '' Then
        Begin
            Result := Hit;
            Exit;
        End;
    End;
    Holders := EdProjectsOf(Front);
    If Holders <> '' Then
    Begin
        N := EdFieldCount(Holders, '|');
        For I := 0 To N - 1 Do
        Begin
            Proj := OpenProjectAt(Workspace, EdPart(Holders, '|', I));
            Result := EdAddPath(Result, OnlyDistinctPath(DocPathsNamedIn(Proj, Name, '')));
        End;
    End;
    If Result <> '' Then Exit;
    For I := -1 To Workspace.DM_ProjectCount - 1 Do
    Begin
        Proj := Nil;
        Try
            If I < 0 Then Proj := Workspace.DM_FreeDocumentsProject
            Else Proj := Workspace.DM_Projects(I);
        Except
            Proj := Nil;
        End;
        If Proj <> Nil Then
        Begin
            For J := 0 To Proj.DM_LogicalDocumentCount - 1 Do
            Begin
                Doc := Nil;
                Try Doc := Proj.DM_LogicalDocuments(J); Except Doc := Nil; End;
                Full := '';
                If Doc <> Nil Then
                Begin
                    Try Full := Doc.DM_FullPath; Except Full := ''; End;
                End;
                If (Full <> '') And (UpperCase(ExtractFileName(Full)) = Name) Then
                Begin
                    Full := EdOpenFullPath(Full);
                    If EdLooksFull(Full) And EdIsOpen(Full) Then
                        Result := EdAddPath(Result, Full);
                End;
            End;
        End;
    End;
End;

{ Mark every open file RAW resolves to; the number marked. AGE is the     }
{ file's age taken before the edit when RAW named that file; else the age }
{ now, after the edit and still before any save of it.                    }
Function EdMarkResolved(Raw : String; Age : Integer; Command : String; Params : String;
    Front : String; Session : String) : Integer;
Var
    Paths, One, Note, Projects, Body : String;
    I, N, UseAge : Integer;
Begin
    Result := 0;
    Paths := EdResolve(Raw, Params, Front);
    If Paths = '' Then Exit;
    N := EdFieldCount(Paths, '|');
    Note := '';
    If N > 1 Then
        Note := 'ambiguous name ' + ExtractFileName(Raw)
            + ': every open file of that name was marked';
    For I := 0 To N - 1 Do
    Begin
        One := EdPart(Paths, '|', I);
        If (One <> '') And EdIsOpen(One) Then
        Begin
            UseAge := Age;
            If (UseAge < 0) Or (EdKey(One) <> EdKey(Raw)) Then UseAge := EdAgeNow(One);
            Body := EdBodyOf(EdRecord, EdKey(One));
            Projects := '';
            If (Body = '') Or (EdPart(Body, Chr(2), 6) <> 'E') Then Projects := EdProjectsOf(One);
            EdMark(One, Projects, UseAge, Command, Session, Note);
            Inc(Result);
        End;
    End;
End;

{ Once a command is done: mark what its handlers noted; and when a command }
{ that edits noted nothing, the document it acted on -- the path it names, }
{ else (that path not being an open document) the one that was in front.  }
{ Not after a refusal (an error reply: handlers refuse before writing),    }
{ but after an exception, which may come after a write. Errs towards       }
{ "unsaved": a mark too many costs a question or a save, a mark missed a   }
{ read of a file that is not what Altium holds.                            }
Procedure EdAfterCommand(Command : String; Params : String; Reply : String; Tag : String;
    RequestId : String; SerialBefore : Integer; Front : String; Target : String;
    TargetAge : Integer; FrontAge : Integer);
Var
    Rest, Item, Session : String;
    P, Q, Marked : Integer;
    Done : Boolean;
Begin
    Session := RequestTag(RequestId);
    Rest := EdPending;
    EdPending := '';
    P := Pos(Chr(3), Rest);
    While P > 0 Do
    Begin
        Item := Copy(Rest, 2, P - 2);
        Rest := Copy(Rest, P + 1, Length(Rest));
        Q := Pos(Chr(2), Item);
        If Q > 0 Then
            Marked := EdMarkResolved(Copy(Item, 1, Q - 1),
                EdAgeOf(Copy(Item, Q + 1, Length(Item))), Command, Params, Front, Session);
        P := Pos(Chr(3), Rest);
    End;
    If EdNoteSerial <> SerialBefore Then Exit;
    If Target = '' Then Exit;
    If CommandOnlyLooks(Command) Or CommandLeavesDocuments(Command, Params) Then Exit;
    { A failed strict preflight is a successful IPC response but no edit.
      Keep the conservative journal fallback for any unknown outcome. }
    If (Command = 'pcb.strict_track_widths') And (Tag <> 'EXCEPTION') Then
        If Pos('"attempted":0,"applied":0,"verified":0,"modified":false', Reply) > 0 Then Exit;
    Done := (Tag = 'EXCEPTION') Or (Pos('"success":true', Copy(Reply, 1, 300)) > 0);
    If Not Done Then Exit;
    Marked := EdMarkResolved(Target, TargetAge, Command, Params, Front, Session);
    If (Marked = 0) And (Front <> '') And (EdKey(Front) <> EdKey(Target)) Then
        Marked := EdMarkResolved(Front, FrontAge, Command, Params, Front, Session);
End;

{ The record after a start or a script restart is what the journal says:  }
{ replayed (EdReplay), checked against the disk and what is open as       }
{ EdRefresh does, then written back short: to a temporary file first and  }
{ swapped in by delete + rename, so a crash during the rewrite leaves the  }
{ old journal, or the new one under the temporary name, read next time.   }
{ An Altium restart that reopened an edited document from disk leaves its }
{ entry unsaved: nothing tells that reload apart, and a save then writes  }
{ the same content back.                                                  }
Procedure EdUnwind(Dummy : Integer);
Var
    SL : TStringList;
    Journal, Tmp, Text, Snapshot, Key, Body : String;
    N : Integer;
    F : TextFile;
Begin
    EdRecord := '';
    EdPending := '';
    EdSeq := 0;
    Journal := EdJournalPath(0);
    Tmp := Journal + '.tmp';
    Text := '';
    SL := TStringList.Create;
    Try
        If FileExists(Journal) Then
        Begin
            If LoadTextFile(SL, Journal) Then Text := SL.Text;
        End
        Else
        Begin
            If FileExists(Tmp) Then
                If LoadTextFile(SL, Tmp) Then Text := SL.Text;
        End;
    Finally
        SL.Free;
    End;
    EdRecord := EdReplay(Text);
    EdQuiet := True;
    Try
        EdRefresh(1);
    Finally
        EdQuiet := False;
    End;
    Try
        AssignFile(F, Tmp);
        Rewrite(F);
        Try
            N := 0;
            Snapshot := EdRecord;
            Key := EdKeyAt(Snapshot, 0);
            While Key <> '' Do
            Begin
                Body := EdBodyOf(Snapshot, Key);
                EdSeq := EdSeq + 1;
                WriteLn(F, EdJournalLine(EdSeq, EdPart(Body, Chr(2), 2),
                    EdPart(Body, Chr(2), 6), Body));
                Inc(N);
                Key := EdKeyAt(Snapshot, N);
            End;
        Finally
            CloseFile(F);
        End;
        If FileExists(Journal) Then DeleteFile(Journal);
        RenameFile(Tmp, Journal);
    Except
        EdJournalFailed := EdJournalFailed + 1;
    End;
End;

{..............................................................................}
{ The documents a command opened. Before the handler runs, the dispatcher    }
{ notes which documents named in the command's parameters are loaded; the    }
{ reply lists, as opened_documents, those loaded after it that were not      }
{ before. A session can then close what it opened and nothing else: never a  }
{ document the person had open, and never a project, which is not named here.}
{..............................................................................}

Function DocLoaded(Path : String) : Boolean;
Begin
    Result := False;
    If Path = '' Then Exit;
    Try
        If Client.GetDocumentByPath(Path) <> Nil Then Result := True;
    Except
        Result := False;
    End;
End;

{ Add VALUE to PATHS when it is a full file path: a folder and an extension. }
Procedure AddDocPath(Paths : TStringList; Value : String);
Begin
    If LowerCase(Copy(Value, 1, 4)) = 'doc:' Then Value := Copy(Value, 5, Length(Value));
    If Pos(Chr(92), Value) = 0 Then Exit;
    If Pos('.', ExtractFileName(Value)) = 0 Then Exit;
    If Paths.IndexOf(Value) < 0 Then Paths.Add(Value);
End;

Procedure CollectDocPaths(Params : String; Paths : TStringList);
Begin
    AddDocPath(Paths, ExtractJsonValue(Params, 'target_document'));
    AddDocPath(Paths, ExtractJsonValue(Params, 'board_path'));
    AddDocPath(Paths, ExtractJsonValue(Params, 'expect_file'));
    AddDocPath(Paths, ExtractJsonValue(Params, 'file_path'));
    AddDocPath(Paths, ExtractJsonValue(Params, 'library_path'));
    AddDocPath(Paths, ExtractJsonValue(Params, 'sheet_path'));
    AddDocPath(Paths, ExtractJsonValue(Params, 'document_path'));
    AddDocPath(Paths, ExtractJsonValue(Params, 'outjob_path'));
    AddDocPath(Paths, ExtractJsonValue(Params, 'scope'));
End;

{ '1' or '0' for each of PATHS, in order: loaded now. }
Function LoadedNow(Paths : TStringList) : String;
Var
    K : Integer;
Begin
    Result := '';
    For K := 0 To Paths.Count - 1 Do
        If DocLoaded(Paths[K]) Then Result := Result + '1' Else Result := Result + '0';
End;

{ The opened_documents field: those of PATHS loaded now and not BEFORE; '' for none. }
Function OpenedDocumentsField(Paths : TStringList; Before : String) : String;
Var
    K : Integer;
    Items : String;
Begin
    Result := '';
    Items := '';
    For K := 0 To Paths.Count - 1 Do
        If (Copy(Before, K + 1, 1) = '0') And DocLoaded(Paths[K]) Then
        Begin
            If Items <> '' Then Items := Items + ',';
            Items := Items + '"' + EscapeJsonString(Paths[K]) + '"';
        End;
    If Items <> '' Then Result := '"opened_documents":[' + Items + ']';
End;

{ The refusal for a write by REQUESTID's session to PATH, '' when allowed. }
Function OwnerRefusal(Path : String; RequestId : String; Command : String) : String;
Var
    Rec, Owner : String;
    Age : Integer;
Begin
    Result := '';
    Rec := OwnerRecord(OwnerKey(Path));
    If Rec = '' Then Exit;
    Owner := OwnerField(Rec, 0);
    If Owner = RequestTag(RequestId) Then Exit;
    Age := OwnerAgeMs(Rec);
    If Age >= OWNER_IDLE_MS Then Exit;
    Result := BuildErrorResponse(RequestId, 'DOCUMENT_IN_USE',
        Command + ' is refused: ' + Path + ' is being edited by another '
        + 'Claude session (' + Owner + ', last ' + OwnerField(Rec, 2) + ' '
        + IntToStr(Age Div 1000) + ' s ago). Nothing was changed. Work on '
        + 'another document, or ask the user: application.claim_document '
        + '(app_claim_document) hands it over when they say so. It is free '
        + 'again when that session releases it (app_release_document) or '
        + 'has left it alone for '
        + IntToStr(OWNER_IDLE_MS Div 60000) + ' minutes.');
End;

Function SettingRefusal(Command : String; Params : String; RequestId : String) : String;
Begin
    Result := '';
    If (EditsMode = 'readonly') And Not CommandIsReadOnly(Command) Then
        Result := BuildErrorResponse(RequestId, 'READ_ONLY',
            Command + ' is refused: edits are set to read-only on the '
            + 'Config tab of the bridge panel in Altium. Only commands '
            + 'that leave the design alone run.')
    Else If (DeletingMode = 'refused') And CommandDeletes(Command, Params) Then
        Result := BuildErrorResponse(RequestId, 'DELETE_REFUSED',
            Command + ' is refused: deleting is switched off on the Config '
            + 'tab of the bridge panel in Altium. Nothing was deleted.')
    Else If (ClosingMode = 'refused') And CommandCloses(Command) Then
        Result := BuildErrorResponse(RequestId, 'CLOSE_REFUSED',
            Command + ' is refused: closing documents is switched off on the '
            + 'Config tab of the bridge panel in Altium. Nothing was closed.');
End;

{ SessionFocus - put the session's own document back in front, in the same }
{ turn of the loop as its command, so nothing can move it in between. Pin   }
{ is the session_doc_path its server sent. Returns the envelope field that }
{ says what happened, '' when nothing did. Only an open document is shown: }
{ a closed one is reported, never reopened, because reopening outside its  }
{ project makes it a free document.                                        }
Function SessionFocus(PinIn : String) : String;
Var
    Pin, Current, After : String;
    ServerDoc : IServerDocument;
Begin
    Result := '';
    { Both spelled one way: C:/x and C:\x name the same file but open as two }
    { documents, and a mismatch here would re-show it on every command.    }
    Pin := CanonicalPathValue('file_path', PinIn);
    Current := CanonicalPathValue('file_path', CurrentFocusedDocPath(0));
    If SessionFocusAction(Pin, Current) <> 'restore' Then Exit;
    ServerDoc := Nil;
    Try ServerDoc := Client.GetDocumentByPath(Pin); Except ServerDoc := Nil; End;
    If ServerDoc = Nil Then
    Begin
        Result := '"session_document":' + JsonObj(
            JsonStr('missing', Pin) + ',' + JsonStr('kept', Current) + ',' +
            JsonStr('note', 'This session''s document is no longer open, so '
                + 'the command ran on the one in front.'));
        Exit;
    End;
    Try Client.ShowDocument(ServerDoc); Except End;
    After := CanonicalPathValue('file_path', CurrentFocusedDocPath(0));
    If UpperCase(After) <> UpperCase(Pin) Then
    Begin
        Result := '"session_document":' + JsonObj(
            JsonStr('not_restored', Pin) + ',' + JsonStr('kept', After) + ',' +
            JsonStr('note', 'The focus had moved and this session''s '
                + 'document could not be put back, so the command ran on '
                + 'the one in front.'));
        Exit;
    End;
    Result := '"session_document":' + JsonObj(
        JsonStr('restored', Pin) + ',' + JsonStr('from', Current));
End;

{..............................................................................}
{ ENSURE (#428): a command names its document by FULL PATH, and the bridge   }
{ puts that document in front, inside its project, or refuses the command.  }
{                                                                              }
{ A write used to land on whatever was in front: most handlers take the      }
{ board or sheet in front, and when the session's own document could not be }
{ put back the command ran anyway. A request may now carry target_document  }
{ and target_project, both ABSOLUTE. Before the handler runs, EnsureTarget:  }
{   1. refuses any other spelling: relative, forward slashes, a . or ..      }
{      part, a short 8.3 name (it opens a second copy) -- BAD_TARGET;        }
{   2. refuses a pcb. command at a sheet, a library. command at a board     }
{      -- KIND_MISMATCH;                                                      }
{   3. opens target_project if it is not open (a member opened while its     }
{      project is closed loads as an orphan: no project lists it);          }
{   4. refuses a document its project does not list -- NOT_IN_PROJECT;      }
{   5. opens the document if it is not loaded, inside its project; without  }
{      a project it must be loaded already -- NOT_OPEN;                     }
{   6. brings it to the front and checks the front is that file -- else     }
{      WRONG_DOCUMENT; for a project. command, or a project with no         }
{      document, also that the focused project is target_project -- else    }
{      WRONG_PROJECT (a file shared by two open projects focuses the first).}
{ Nothing runs after a refusal. A request with no target is untouched.       }
{ Returns '' (no target), the reply's "target" field, or an error reply.    }
{..............................................................................}

{ The path helpers (EnsurePathProblem, EnsureKindProblem, EnsureSame,       }
{ EnsureMember, EnsureOpen) are in Application.pas, shared with             }
{ set_active_document / set_active_project.                                  }

{ Bring a document of PROJECT that no other open project lists to the front, }
{ so the focused project is PROJECT. True when it is.                        }
Function EnsureFocusProject(Workspace : IWorkspace; Project : IProject; Prj : String) : Boolean;
Var
    I, Pass : Integer;
    D : IDocument;
    P, Holders : String;
    ServerDoc : IServerDocument;
Begin
    Result := FocusedProjectPathIs(Prj);
    If Result Then Exit;
    { A document of this project alone is shown: one already loaded first     }
    { (pass 0), and only when none will do is one opened (pass 1), so moving   }
    { the focus does not load a board for nothing.                             }
    For Pass := 0 To 1 Do
    For I := 0 To Project.DM_LogicalDocumentCount - 1 Do
    Begin
        D := Nil;
        Try D := Project.DM_LogicalDocuments(I); Except D := Nil; End;
        If D = Nil Then Continue;
        P := '';
        Try P := D.DM_FullPath; Except P := ''; End;
        If EnsureDocKind(P) = '' Then Continue;
        Holders := ProjectsHoldingJson(P);
        If Pos('","', Holders) > 0 Then Continue;
        ServerDoc := Nil;
        Try ServerDoc := Client.GetDocumentByPath(P); Except ServerDoc := Nil; End;
        If (ServerDoc = Nil) And (Pass = 1) Then
            If FileExists(P) Then ServerDoc := EnsureOpen(P);
        If ServerDoc = Nil Then Continue;
        Try Client.ShowDocument(ServerDoc); Except End;
        Result := FocusedProjectPathIs(Prj);
        If Result Then Exit;
    End;
End;

Function EnsureTarget(Command : String; Params : String; RequestId : String) : String;
Var
    Doc, Prj, Why, Front : String;
    Workspace : IWorkspace;
    Project : IProject;
    ServerDoc : IServerDocument;
    Opened, Fronted, ProjectOpened, NeedProject : Boolean;
Begin
    Result := '';
    Doc := Trim(ExtractJsonValue(Params, 'target_document'));
    Prj := Trim(ExtractJsonValue(Params, 'target_project'));
    If (Doc = '') And (Prj = '') Then Exit;

    If Doc <> '' Then
    Begin
        Why := EnsurePathProblem(Doc, False);
        If Why <> '' Then
        Begin
            Result := BuildErrorResponse(RequestId, 'BAD_TARGET', 'target_document ' + Doc
                + ': ' + Why + '. Name the document by its full absolute path. Nothing was run.');
            Exit;
        End;
        Why := EnsureKindProblem(Command, Doc);
        If Why <> '' Then
        Begin
            Result := BuildErrorResponse(RequestId, 'KIND_MISMATCH', Command + ' at '
                + Doc + ': ' + Why + '. Nothing was run.');
            Exit;
        End;
    End;
    If Prj <> '' Then
    Begin
        Why := EnsurePathProblem(Prj, True);
        If Why <> '' Then
        Begin
            Result := BuildErrorResponse(RequestId, 'BAD_TARGET', 'target_project ' + Prj
                + ': ' + Why + '. Name the project by its full absolute path. Nothing was run.');
            Exit;
        End;
    End;

    Workspace := Nil;
    Try Workspace := GetWorkspace; Except Workspace := Nil; End;
    If Workspace = Nil Then
    Begin
        Result := BuildErrorResponse(RequestId, 'TARGET_FAILED',
            'No workspace: the target cannot be checked. Nothing was run.');
        Exit;
    End;

    Opened := False;
    Fronted := False;
    ProjectOpened := False;
    Project := Nil;
    If Prj <> '' Then
    Begin
        Project := OpenProjectAt(Workspace, Prj);
        If Project = Nil Then
        Begin
            If Not FileExists(Prj) Then
            Begin
                Result := BuildErrorResponse(RequestId, 'TARGET_NOT_FOUND', 'target_project '
                    + Prj + ' does not exist. Nothing was run.');
                Exit;
            End;
            ResetParameters;
            AddStringParameter('ObjectKind', 'Project');
            AddStringParameter('FileName', Prj);
            RunProcess('WorkspaceManager:OpenObject');
            Try Workspace := GetWorkspace; Except End;
            Project := OpenProjectAt(Workspace, Prj);
            If Project = Nil Then
            Begin
                Result := BuildErrorResponse(RequestId, 'TARGET_FAILED', 'target_project '
                    + Prj + ' did not open. Nothing was run.');
                Exit;
            End;
            ProjectOpened := True;
        End;
    End;

    If Doc <> '' Then
    Begin
        If (Project <> Nil) And Not EnsureMember(Project, Doc) Then
        Begin
            Result := BuildErrorResponse(RequestId, 'NOT_IN_PROJECT', 'target_document '
                + Doc + ' is not a document of ' + Prj + ' (open projects listing it: '
                + ProjectsHoldingJson(Doc) + '). Nothing was run.');
            Exit;
        End;
        ServerDoc := Nil;
        Try ServerDoc := Client.GetDocumentByPath(Doc); Except ServerDoc := Nil; End;
        If ServerDoc = Nil Then
        Begin
            If Project = Nil Then
            Begin
                Result := BuildErrorResponse(RequestId, 'NOT_OPEN', 'target_document ' + Doc
                    + ' is not open. Name its project (target_project) to have it opened'
                    + ' inside it. Nothing was run.');
                Exit;
            End;
            If Not FileExists(Doc) Then
            Begin
                Result := BuildErrorResponse(RequestId, 'TARGET_NOT_FOUND', 'target_document '
                    + Doc + ' is listed by ' + Prj + ' but is not on disk. Nothing was run.');
                Exit;
            End;
            ServerDoc := EnsureOpen(Doc);
            If ServerDoc = Nil Then
            Begin
                Result := BuildErrorResponse(RequestId, 'TARGET_FAILED', 'target_document '
                    + Doc + ' did not open. Nothing was run.');
                Exit;
            End;
            Opened := True;
        End;
        Front := EdFrontPath(0);
        If Not EnsureSame(Front, Doc) Then
        Begin
            Try Client.ShowDocument(ServerDoc); Except End;
            Fronted := True;
            Front := EdFrontPath(0);
        End;
        { EdFrontMatches: on AD 20 a free document's front path is its bare
          name and the identity of the shown document settles the check. }
        If Not EdFrontMatches(Doc, Front, ServerDoc) Then
        Begin
            Result := BuildErrorResponse(RequestId, 'WRONG_DOCUMENT', 'target_document ' + Doc
                + ' could not be brought to the front (' + Front + ' is). Nothing was run.');
            Exit;
        End;
    End;

    NeedProject := (Project <> Nil) And ((Doc = '')
        Or (LowerCase(Copy(Trim(Command), 1, 8)) = 'project.'));
    If NeedProject Then
    Begin
        If (Doc = '') Then
        Begin
            If Not FocusedProjectPathIs(Prj) Then Fronted := True;
            If Not EnsureFocusProject(Workspace, Project, Prj) Then
            Begin
                Result := BuildErrorResponse(RequestId, 'WRONG_PROJECT', 'target_project '
                    + Prj + ' could not be made the focused project (no document of it'
                    + ' alone could be brought to the front). Nothing was run.');
                Exit;
            End;
        End;
        If (Doc <> '') And Not FocusedProjectPathIs(Prj) Then
        Begin
            { A file several open projects list leaves Altium on the project      }
            { that was focused before. Focus the named one through a document of }
            { it alone, then show the file again: Altium then stays on it.        }
            EnsureFocusProject(Workspace, Project, Prj);
            Try Client.ShowDocument(ServerDoc); Except End;
            Fronted := True;
            Front := EdFrontPath(0);
            If (Not EdFrontMatches(Doc, Front, ServerDoc)) Or (Not FocusedProjectPathIs(Prj)) Then
            Begin
                Result := BuildErrorResponse(RequestId, 'WRONG_PROJECT', 'target_document '
                    + Doc + ' is listed by several open projects ('
                    + ProjectsHoldingJson(Doc) + ') and Altium could not be brought onto '
                    + Prj + ' with it in front (' + Front + ' is in front). Nothing was run.');
                Exit;
            End;
        End;
    End;

    Result := '"target":' + JsonObj(JsonStr('document', Doc) + ','
        + JsonStr('project', Prj) + ',' + JsonBool('project_opened', ProjectOpened) + ','
        + JsonBool('opened', Opened) + ',' + JsonBool('fronted', Fronted));
End;

Function ProcessSingleRequest(Dummy : Integer): Boolean;
Var
    RequestPath, RequestId : String;
    RequestContent, ResponseContent : String;
    Command, Params, ProtoVer, EnvelopeError : String;
    ExceptionMsg : String;
    FocusBefore, FocusAfter, SessionNote : String;
    EnsureOut, EnsureRefusal, EnsureNote : String;
    StartMs, DurationMs : Cardinal;
    PhaseStartMs, SetupMs, HandlerMs, WriteMs : Cardinal;
    ResultTag : String;
    DashIsError : Boolean;
    Actor, OwnTarget : String;
    Writes, OwnRefused : Boolean;
    DashDetail, DashErrPayload, DashCode : String;
    NamedDocs : TStringList;
    LoadedBefore, OpenedField : String;
    EdFront, EdTarget : String;
    EdSerialBefore, EdTargetAge, EdFrontAge : Integer;
Begin
    Result := False;
    If WorkspaceDir = '' Then EnsureWorkspaceDir(0);

    If Not ScanForRequestFile(RequestPath, RequestId) Then Exit;

    // Read the request file
    RequestContent := ReadFileContent(RequestPath);
    // Remove the request file regardless of read outcome, so it runs once
    TakeRequestFile(RequestPath, RequestId);

    If RequestContent = '' Then
    Begin
        { ReadFileContent already retried 12 times over ~180ms for a       }
        { transient sharing violation, so an empty result here means the   }
        { file was genuinely empty or still locked. Deleting it and        }
        { exiting SILENTLY left the caller to wait out its entire deadline }
        { and report a plain timeout, which reads exactly like a wedged    }
        { polling loop and sends the user hunting the wrong fault.          }
        {                                                                   }
        { The id came from the FILENAME via ScanForRequestFile and has not  }
        { been overwritten by the body's id yet, so the call can still be   }
        { answered with the actual reason.                                  }
        If IsValidRequestId(RequestId) Then
            WriteResponseFile(RequestId,
                BuildErrorResponse(RequestId, 'REQUEST_UNREADABLE',
                    'Request file was empty or unreadable after 12 retries '
                    + 'and has been discarded. The polling loop is healthy; '
                    + 'retry the call.'));
        Exit;
    End;

    // ID arrives in the JSON body. Per-request response files use it for
    // the filename so concurrent callers each get an isolated response file.
    RequestId := ExtractJsonValue(RequestContent, 'id');
    Command := ExtractJsonValue(RequestContent, 'command');
    Params := ExtractJsonValue(RequestContent, 'params');
    ProtoVer := ExtractJsonValue(RequestContent, 'protocol_version');

    EnvelopeError := ValidateRequestEnvelope(RequestId, Command);
    If EnvelopeError <> '' Then
    Begin
        // Without a valid id we can't write a per-request response file;
        // fall back to writing response.json so Python can still pick it up.
        If IsValidRequestId(RequestId) Then
            WriteResponseFile(RequestId,
                BuildErrorResponse(RequestId, 'MALFORMED_REQUEST', EnvelopeError))
        Else
            WriteFileContent(WorkspaceDir + 'response.json',
                BuildErrorResponse('', 'MALFORMED_REQUEST', EnvelopeError));
        Result := True;
        Exit;
    End;

    If (ProtoVer <> '') And (ProtoVer <> IntToStr(PROTOCOL_VERSION)) Then
    Begin
        WriteResponseFile(RequestId,
            BuildErrorResponseDetailed(RequestId, 'PROTOCOL_VERSION_MISMATCH',
                'Client protocol_version=' + ProtoVer +
                ' does not match server PROTOCOL_VERSION=' + IntToStr(PROTOCOL_VERSION) +
                '. Update the eda-agent client or restart the Altium script.',
                '{"client_version":' + ProtoVer +
                ',"server_version":' + IntToStr(PROTOCOL_VERSION) + '}'));
        Result := True;
        Exit;
    End;

    StatusLastCommand := Command;
    Inc(StatusRequestCount);
    StartMs := GetTickCount;
    SetupMs := 0;
    HandlerMs := 0;
    WriteMs := 0;
    ResultTag := 'OK';

    { MCP liveness: any inbound command (typically application.ping every }
    { 30 s) keeps the Open Dashboard button enabled.                       }
    LastPingMs := StartMs;

    { Spinner + in-flight readout on the dashboard. Reset on exit so the }
    { status pill drops back to idle/paused/green when we're done.       }
    SetInFlight(Command);

    { WHERE THE CALLER WAS LOOKING, BEFORE THE HANDLER RAN.
      Nearly every tool acts on the focused document, and several change
      it as a side effect of doing their job. Nothing announced that.
      Measured: lib_probe_footprint focused a PcbLib to read it, the
      obj_switch_view that followed switched the LIBRARY into 3D, and the
      session spent a long time looking for a placement bug that was not
      there.
      Captured here rather than per handler because there are hundreds of
      them and this is the one place every command passes through.
      Taken AFTER the session's own document is put back, so the note
      below reports only what the handler itself moved. }
    SessionNote := SessionFocus(ExtractJsonValue(RequestContent, 'session_doc_path'));
    FocusBefore := CurrentFocusedDocPath(0);
    { What a write would act on: a path the command names, else the
      document in front once the session's own is back. }
    Actor := LowerCase(ExtractJsonValue(RequestContent, 'actor'));
    Writes := ExtractJsonValue(RequestContent, 'writes') = '1';
    OwnTarget := CommandTarget(Params, FocusBefore);
    ResetNextStep(0);
    { Which documents the command names are loaded before it runs. }
    NamedDocs := TStringList.Create;
    CollectDocPaths(Params, NamedDocs);
    LoadedBefore := LoadedNow(NamedDocs);
    { ENSURE (#428): the document the request names, by full path, put in   }
    { front inside its project, or the command refused before it runs.      }
    EnsureOut := '';
    Try
        EnsureOut := EnsureTarget(Command, Params, RequestId);
    Except
        EnsureOut := BuildErrorResponse(RequestId, 'TARGET_FAILED',
            'Checking the target raised an error. Nothing was run.');
    End;
    EnsureRefusal := '';
    EnsureNote := '';
    If Copy(EnsureOut, 1, 1) = '{' Then EnsureRefusal := EnsureOut;
    If Copy(EnsureOut, 1, 1) = '"' Then EnsureNote := EnsureOut;
    If EnsureNote <> '' Then
    Begin
        FocusBefore := CurrentFocusedDocPath(0);
        OwnTarget := CommandTarget(Params, FocusBefore);
    End;
    { The bridge's unsaved record (EdAfterCommand): what a command that
      edits acts on, and the files' ages, taken before the handler runs. }
    EdPending := '';
    EdSerialBefore := EdNoteSerial;
    EdFront := '';
    EdTarget := '';
    EdTargetAge := -1;
    EdFrontAge := -1;
    If Not CommandOnlyLooks(Command) Then
    Begin
        Try
            EdFront := EdFrontPath(0);
            EdTarget := CommandTarget(Params, EdFront);
            EdTargetAge := EdAgeNow(EdTarget);
            EdFrontAge := EdAgeNow(EdFront);
        Except
            EdTarget := '';
        End;
    End;

    ExceptionMsg := '';
    { Heartbeat: write progress_<id>.json so Python can distinguish "still      }
    { working" from "polling loop dead" when the 10 s default deadline runs   }
    { out on a legitimately-slow handler. Delete only AFTER writing the       }
    { response, so at no point are both files missing.                        }
    StartProgress(RequestId);
    LastErrorId := '';
    LastErrorCode := '';
    LastErrorMsg := '';
    Try
        Try
            { The Config tab's permissions: refused here, where every request
              passes, so a client running older Python is held to them too. }
            SetupMs := GetTickCount - StartMs;
            ResponseContent := SettingRefusal(Command, Params, RequestId);
            If (ResponseContent = '') And (EnsureRefusal <> '') Then
                ResponseContent := EnsureRefusal;
            { A write from a session's tool call, never the person at the
              dashboard, may not land on a document another session is
              editing (OwnerRefusal). }
            OwnRefused := False;
            If (ResponseContent = '') And Writes And (Actor <> 'user')
                And Not CommandOnlyLooks(Command) Then
            Begin
                ResponseContent := OwnerRefusal(OwnTarget, RequestId, Command);
                OwnRefused := ResponseContent <> '';
            End;
            If ResponseContent = '' Then
            Begin
                PhaseStartMs := GetTickCount;
                Try
                    ResponseContent := ProcessCommand(Command, Params, RequestId);
                Finally
                    HandlerMs := GetTickCount - PhaseStartMs;
                End;
            End;
            If Writes And (Actor <> 'user') And (Not OwnRefused) And (EnsureRefusal = '')
                And (OwnTarget <> '') And Not CommandOnlyLooks(Command) Then
                OwnerSet(OwnerKey(OwnTarget), RequestTag(RequestId), Command);
        Except
            ExceptionMsg := 'Unhandled exception processing: ' + Command;
            ResponseContent := BuildErrorResponse(RequestId, 'INTERNAL_ERROR', ExceptionMsg);
            ResultTag := 'EXCEPTION';
        End;

        { The bridge's own record of unsaved documents, marked here where
          every command passes, so no handler has to remember to; on the
          exception path too, as for the compiled netlist below. Journaled
          before the reply is written. }
        Try
            EdAfterCommand(Command, Params, ResponseContent, ResultTag, RequestId,
                EdSerialBefore, EdFront, EdTarget, EdTargetAge, EdFrontAge);
        Except
            EdJournalFailed := EdJournalFailed + 1;
        End;

        { The compiled netlist is stale the moment anything is written, and
          this is the one place every command passes through, so it is done
          here rather than in each of the hundreds of handlers.

          On the exception path too, deliberately: a handler that threw part
          way through may well have written something first, and that is
          exactly when a cached netlist is worth least. }
        If Not CommandIsReadOnly(Command) Then InvalidateCompileCache(0);
        If Not CommandOnlyLooks(Command) Then CommandSerial := CommandSerial + 1;

        If ResponseContent = '' Then
        Begin
            // Handler returned nothing, degenerate but recoverable. Synthesise
            // an INTERNAL_ERROR rather than leaving the caller polling forever.
            ResponseContent := BuildErrorResponse(RequestId, 'INTERNAL_ERROR',
                'Handler returned empty response for: ' + Command);
            ResultTag := 'EMPTY';
        End;

        { Say so if the active document moved. Appended as a sibling of
          data rather than merged into it, because data is whatever the
          handler chose to return and this must not depend on its shape.
          Silent when nothing moved, which is the overwhelming majority. }
        { The follow-up this reply owes, if the handler named one. }
        If PendingNextStep(0) <> '' Then
            ResponseContent := AppendEnvelopeField(ResponseContent,
                JsonStr('next_step', PendingNextStep(0)));

        If SessionNote <> '' Then
            ResponseContent := AppendEnvelopeField(ResponseContent, SessionNote);
        If EnsureNote <> '' Then
            ResponseContent := AppendEnvelopeField(ResponseContent, EnsureNote);

        OpenedField := OpenedDocumentsField(NamedDocs, LoadedBefore);
        If OpenedField <> '' Then
            ResponseContent := AppendEnvelopeField(ResponseContent, OpenedField);

        FocusAfter := CurrentFocusedDocPath(0);
        If FocusAfter <> FocusBefore Then
            ResponseContent := AppendEnvelopeField(ResponseContent,
                '"active_document_changed":' + JsonObj(
                    JsonStr('from', FocusBefore) + ',' +
                    JsonStr('to', FocusAfter) + ',' +
                    JsonStr('note', 'this command moved the focused '
                        + 'document. Tools that act on the focused '
                        + 'document will now act on the new one.')));

        PhaseStartMs := GetTickCount;
        WriteResponseFile(RequestId, ResponseContent);
        WriteMs := GetTickCount - PhaseStartMs;
    Finally
        EndProgress(RequestId);
        NamedDocs.Free;
    End;

    DurationMs := GetTickCount - StartMs;
    StatusTotalAltiumMs := StatusTotalAltiumMs + DurationMs;

    { The dashboard's cockpit polls pcb.cockpit_state every few seconds;  }
    { logged, it would bury every other line. Only a failed one is kept.  }
    If (Command <> 'pcb.cockpit_state') Or (ResultTag <> 'OK') Then
        AppendLog(FormatLogStamp(0) + ',' + IntToStr(DurationMs) + ',' + Command + ',' + ResultTag
                  + ',' + IntToStr(Length(ResponseContent)) + ',' + Copy(ResponseContent, 1, 200)
                  + #9 + 'phase_ms=' + IntToStr(SetupMs) + '/' + IntToStr(HandlerMs)
                  + '/' + IntToStr(WriteMs));

    { Surface the error message to the dashboard (inline detail row + last- }
    { error banner) when the response is success=false.                    }
    { The reply is never parsed whole here: indexing a reply of several    }
    { hundred KB character by character held Altium's main thread for      }
    { minutes after the reply was already sent. The envelope says          }
    { success:false within its first fields; only then is the error read,  }
    { from what the handler recorded when it built it, else from a reply   }
    { small enough to parse. The recorded error is used only when it is    }
    { this reply's: a failed reply has data null, so its code sits in the  }
    { first few hundred characters.                                        }
    DashIsError := (ResultTag = 'EXCEPTION');
    DashErrPayload := '';
    DashDetail := '';
    DashCode := '';
    If Pos('"success":false', Copy(ResponseContent, 1, 200)) > 0 Then
    Begin
        DashIsError := True;
        If (LastErrorId = RequestId) And (LastErrorCode <> '')
            And (Pos('"error":{"code":"' + LastErrorCode + '"',
                     Copy(ResponseContent, 1, 400)) > 0) Then
        Begin
            DashCode := LastErrorCode;
            DashDetail := LastErrorMsg;
        End
        Else If Length(ResponseContent) <= 65536 Then
        Begin
            DashErrPayload := ExtractJsonValue(ResponseContent, 'error');
            If (DashErrPayload <> '') And (DashErrPayload <> 'null') Then
            Begin
                DashCode    := ExtractJsonValue(DashErrPayload, 'code');
                DashDetail  := ExtractJsonValue(DashErrPayload, 'message');
            End;
        End;
        { Explicit Begin/End around each branch, DelphiScript parser   }
        { trips on `Else If` without them.                               }
        If (DashCode <> '') And (DashDetail <> '') Then
        Begin
            DashDetail := DashCode + ': ' + DashDetail;
        End
        Else
        Begin
            If (DashCode <> '') Then DashDetail := DashCode;
        End;
    End;
    { Nor in the status window's list: a cockpit poll that worked is noise. }
    If (Command <> 'pcb.cockpit_state') Or DashIsError Then
        AppendLogLine(Command, DurationMs, DashIsError, RequestId, DashDetail);

    ResetInFlight(0);

    Result := True;
End;


{..............................................................................}
{ Clean up state left by the MCP server before exiting. Deletes any leftover   }
{ per-request IPC files and flushes the UI.                                    }
{                                                                              }
{ Lives here rather than in Dispatcher.pas because FinalisePump below calls it }
{ and Dispatcher.pas compiles LAST, so a call the other way would point        }
{ forward and DelphiScript has no forward declarations.                        }
{..............................................................................}

Procedure CleanupMCPServer(Dummy : Integer);
Begin
    CleanupOrphanRequests(0);
    CleanupOrphanProgress(0);
    Application.ProcessMessages;
End;


{..............................................................................}
{ End the session: stop the timer, log the session end, put the dashboard away }
{ and clear the IPC files.                                                     }
{                                                                              }
{ IDEMPOTENT, and it has to be, because two different paths reach it. Closing  }
{ the form hides it, and a hidden form's timer stops, so the close handler     }
{ must finalise on the spot rather than leave it to a tick that is never       }
{ coming. Every other stop (Detach, stop file, stop command, auto-shutdown,    }
{ Altium quitting) leaves the form up, so the next tick finalises instead.     }
{..............................................................................}

Procedure FinalisePump(Dummy : Integer);
Var
    QuitTag : String;
Begin
    If PumpFinalised Then Exit;
    PumpFinalised := True;
    Running := False;

    { FIRST, and unconditionally. A tick that fires after this point would }
    { run against an engine Altium may already be unloading.                }
    Try tmr_Poll.Enabled := False; Except { the engine is going away; nothing is left to tell } End;
    Try
        If (WorkspaceDir <> '') And FileExists(WorkspaceDir + WAKE_READY_FILE) Then
            DeleteFile(WorkspaceDir + WAKE_READY_FILE);
    Except { best-effort wake marker cleanup } End;

    QuitTag := 'no';
    If PumpQuitting Then QuitTag := 'yes';
    Try
        AppendLog(FormatLogStamp(0) + ',0,_session_end,requests='
                  + IntToStr(StatusRequestCount) + ',quitting=' + QuitTag);
    Except End;

    { WHEN ALTIUM IS QUITTING, STOP HERE.                                   }
    {                                                                       }
    { Measured 2026-09-16: with the timer pump, closing Altium while        }
    { attached no longer hangs it. Altium ran its whole shutdown through to }
    { "Application Finalized" and exited, and Windows logged neither a hang }
    { nor a crash. What it DID raise was an access violation in the         }
    { scripting engine during teardown.                                     }
    {                                                                       }
    { The two steps below are how you earn that: HideStatusForm touches a   }
    { form Altium is in the middle of destroying, and CleanupMCPServer      }
    { calls Application.ProcessMessages, which pumps the message loop while }
    { the host unloads the scripting engine underneath it. Neither buys     }
    { anything on this path. Altium destroys the form itself, and orphaned  }
    { IPC files are purged at the next _session_start, which is exactly     }
    { where the count in the log comes from.                                }
    {                                                                       }
    { On every other exit, Detach, the stop file, application.stop_server   }
    { and auto-shutdown, the engine is alive and Altium keeps running, so   }
    { the dashboard must actually go away and the workspace must be tidied. }
    If PumpQuitting Then Exit;

    { Detach, the stop file, application.stop_server and auto-shutdown all }
    { land here: Altium keeps running, so the dashboard must go away and   }
    { the workspace must be tidied.                                         }
    {                                                                      }
    { DO NOT CALL CleanupMCPServer HERE. Its Application.ProcessMessages   }
    { pumps the message loop from inside this form's OWN timer handler,    }
    { while that same form is being hidden, which re-enters the form as it }
    { tears down. Measured 2026-09-18: pressing Detach raised an access    }
    { violation in the scripting engine, the same one the quit path        }
    { produced before it stopped pumping. The old blocking loop ran this from              }
    { StartMCPServer's exit rather than from a timer event on the form,    }
    { which is why it only appeared once dispatch moved onto the timer.    }
    {                                                                      }
    { The orphan sweeps below are the part that actually matters; the      }
    { message pump was only ever there to flush the UI, and the tick       }
    { returning to Altium does that by itself.                             }
    CleanupOrphanRequests(0);
    CleanupOrphanProgress(0);
    HideStatusForm(0);
End;


{..............................................................................}
{ One poll tick. Replaces one iteration of the old `While Running Do` loop,    }
{ with the same stop conditions in the same order.                             }
{..............................................................................}

Procedure tmr_PollTimer(Sender : TObject);
Var
    HadRequest   : Boolean;
    HadNonPing   : Boolean;
    KeepDraining : Boolean;
    Drained      : Integer;
    NowMs        : Cardinal;
    TargetMs     : Integer;
Begin
    { RE-ENTRANCY GUARD. A tick is not atomic: a handler can run for seconds  }
    { and calls Application.ProcessMessages while it works, which lets this    }
    { same timer fire again underneath it. Unguarded, the second tick would    }
    { pick up the NEXT request while the first is still in flight and the      }
    { counters and the in-flight pill would interleave.                        }
    If PumpInTick Then Exit;
    PumpInTick := True;
    Try
        Try
            If Not Running Then
            Begin
                FinalisePump(0);
                Exit;
            End;
            If Not PumpTicked Then
            Begin
                PumpTicked := True;
                AppendLog(FormatLogStamp(0) + ',0,_tick_first,interval='
                          + IntToStr(PumpInterval));
            End;

            { Altium is closing. The old loop could not get here, because the  }
            { close was dispatched inside its own ProcessMessages and never    }
            { came back; the probe measured a DFM timer still ticking for      }
            { three seconds after IsQuitting flipped, which is what makes this }
            { check reachable at all.                                          }
            Try
                If Client.IsQuitting Then
                Begin
                    PumpQuitting := True;
                    FinalisePump(0);
                    Exit;
                End;
            Except
                { The probe itself throwing means the client is already }
                { going away, which is the quitting case just the same. }
                PumpQuitting := True;
                FinalisePump(0);
                Exit;
            End;

            If FileExists(PumpStopPath) Then
            Begin
                DeleteFile(PumpStopPath);
                FinalisePump(0);
                Exit;
            End;

            { Renew button: reset the real idle deadline once per click. }
            If RenewRequested Then
            Begin
                PumpLastActivityMs := GetTickCount;
                RenewRequested := False;
                UpdateStatsLine(
                    (GetTickCount - StatusStartTick) Div 1000,
                    StatusRequestCount,
                    StatusTotalAltiumMs,
                    AutoShutdownMs Div 1000);
            End;

            { Auto-shutdown after prolonged inactivity. Paused sessions   }
            { never auto-shutdown so the user can step away indefinitely. }
            If PausedFlag Then
                PumpLastActivityMs := GetTickCount;
            If AutoShutdownMs > 0 Then
            Begin
                NowMs := GetTickCount;
                If NowMs >= PumpLastActivityMs Then
                Begin
                    If (NowMs - PumpLastActivityMs) > AutoShutdownMs Then
                    Begin
                        FinalisePump(0);
                        Exit;
                    End;
                End;
            End;

            If PausedFlag Then
            Begin
                { Skip dispatch entirely while paused, but still refresh the }
                { stats so the dashboard countdown stays alive.               }
                UpdateStatsLine(
                    (GetTickCount - StatusStartTick) Div 1000,
                    StatusRequestCount,
                    StatusTotalAltiumMs,
                    AutoShutdownMs Div 1000);
                Exit;
            End;

            { Drain rather than one-per-tick: see PUMP_DRAIN_MAX. Running is }
            { re-tested each pass so a Detach or a close mid-burst stops it. }
            { If btn_WakeClick arrived while PumpInTick held, PumpWakeMissed }
            { triggers one more scan before leaving the guard.               }
            Drained := 0;
            HadRequest := False;
            HadNonPing := False;
            KeepDraining := True;
            While KeepDraining And (Drained < PUMP_DRAIN_MAX) And Running Do
            Begin
                PumpWakeMissed := False;
                While (Drained < PUMP_DRAIN_MAX) And Running Do
                Begin
                    If Not ProcessSingleRequest(0) Then Break;
                    HadRequest := True;
                    If StatusLastCommand <> 'application.ping' Then
                        HadNonPing := True;
                    Inc(Drained);
                    { Yield between requests so a long drain cannot freeze the UI. }
                    { Safe against the timer re-entering here: the guard holds.    }
                    Application.ProcessMessages;
                End;
                KeepDraining := PumpWakeMissed;
            End;

            If HadRequest Then
            Begin
                NowMs := GetTickCount;
                PumpLastActivityMs := NowMs;
                If PumpWakeSeen And (Not PumpWokenTick) Then
                Begin
                    PumpWakeSeen := False;
                    HadNonPing := True;
                End;
                If PumpWakeSeen Then
                Begin
                    PumpIdleCount := 0;
                    TargetMs := PollIntervalWatchdogMs;
                End
                Else If HadNonPing Then
                Begin
                    PumpIdleCount := 0;
                    TargetMs := PollIntervalActiveMs;
                End
                Else
                    TargetMs := PumpInterval;

                If PumpInterval <> TargetMs Then
                Begin
                    PumpInterval := TargetMs;
                    Try tmr_Poll.Interval := PumpInterval; Except { only the poll rate } End;
                End;
                UpdateStatusHeader('idle');
                UpdateStatsLine(
                    (NowMs - StatusStartTick) Div 1000,
                    StatusRequestCount,
                    StatusTotalAltiumMs,
                    (AutoShutdownMs - (NowMs - PumpLastActivityMs)) Div 1000);
                PumpLastStatsTick := NowMs;
                { Perf row already updated in-place by TrackPerf (called }
                { from AppendLogLine inside ProcessSingleRequest). Skip  }
                { the full RefreshPerfPanel rebuild that used to flash  }
                { the visible memo on every command.                     }
            End
            Else
            Begin
                NowMs := GetTickCount;
                If PumpWakeSeen Then
                Begin
                    If PumpInterval <> PollIntervalWatchdogMs Then
                    Begin
                        PumpInterval := PollIntervalWatchdogMs;
                        Try tmr_Poll.Interval := PumpInterval; Except { only the poll rate } End;
                    End;
                End
                Else
                Begin
                    Inc(PumpIdleCount);
                    { Back off to the idle interval. Assigning Interval restarts }
                    { the timer, so only touch it when the value actually        }
                    { changes.                                                    }
                    If PumpIdleCount > IdleThreshold Then
                    Begin
                        If PumpInterval <> PollIntervalIdleMs Then
                        Begin
                            PumpInterval := PollIntervalIdleMs;
                            Try tmr_Poll.Interval := PumpInterval; Except { only the poll rate } End;
                        End;
                    End;
                End;
                If (NowMs < PumpLastStatsTick) Or ((NowMs - PumpLastStatsTick) >= STATS_REFRESH_MS) Then
                Begin
                    UpdateStatsLine(
                        (NowMs - StatusStartTick) Div 1000,
                        StatusRequestCount,
                        StatusTotalAltiumMs,
                        (AutoShutdownMs - (NowMs - PumpLastActivityMs)) Div 1000);
                    PumpLastStatsTick := NowMs;
                End;
            End;
        Except
            { Altium tearing down underneath the tick. Stop quietly, exactly }
            { as the old loop's outer Try/Except did. Treated as quitting:    }
            { whatever threw, the engine is not in a state worth poking       }
            { further on the way out.                                          }
            PumpQuitting := True;
            Try FinalisePump(0); Except End;
        End;
    Finally
        PumpInTick := False;
    End;
End;


{..............................................................................}
{ Event-driven wake handler. Python posts WM_COMMAND (BN_CLICKED) for the      }
{ off-screen btn_Wake button on StatusForm after publishing a request file,    }
{ waking Altium's message loop immediately without stealing focus and letting  }
{ tmr_Poll drop to the slow watchdog interval.                                 }
{..............................................................................}

Procedure btn_WakeClick(Sender : TObject);
Begin
    If Not Running Then Exit;
    PumpWakeSeen := True;
    If PumpInTick Then
    Begin
        PumpWakeMissed := True;
        Exit;
    End;
    PumpWokenTick := True;
    Try
        tmr_PollTimer(Sender);
    Finally
        PumpWokenTick := False;
    End;
End;


{..............................................................................}
{ Start MCP server: arm the poll timer and RETURN.                             }
{                                                                              }
{ The return is the whole point. This used to block for the entire session,    }
{ holding Altium's single-threaded scripting engine, which is what made        }
{ closing Altium hang. Now the engine is free between ticks and Altium's       }
{ close path never waits on a script.                                          }
{                                                                              }
{ Stop methods are unchanged: send application.stop_server, drop a 'stop' file }
{ in the workspace, press Detach, close the dashboard, or wait for             }
{ auto-shutdown. All tunables still come from mcp_config.json via              }
{ LoadMCPConfig; PollIntervalActiveMs and PollIntervalIdleMs are now the       }
{ timer's interval rather than a Sleep length. YieldIterations and             }
{ YieldEveryNActive no longer apply: they existed to hand time back to Altium  }
{ from inside a loop that never returned, and a timer yields by construction.  }
{ They stay in the config so an existing mcp_config.json still loads.          }
{                                                                              }
{ Takes a Dummy argument so it stays OUT of the Run Script dialog. The entry   }
{ the user picks is still StartMCPServer in Dispatcher.pas, which calls this;  }
{ the dialog lists every PARAMETERLESS procedure, so without the argument the  }
{ attach step would sprout a second, near-identical entry to choose between.   }
{..............................................................................}

Procedure StartMCPPump(Dummy : Integer);
Var
    Armed : Boolean;
Begin
    If Running Then Exit;

    InitDefaultConfig(0);
    EnsureWorkspaceDir(0);
    LoadMCPConfig(0);
    LoadSavingSwitch(0);
    LoadPreferences(0);
    { The bridge's record of unsaved documents, rebuilt from its journal:
      what was edited and not saved before a stop, a script restart or a
      crash is known again, and what went away unsaved is reported lost. }
    Try EdUnwind(0); Except EdJournalFailed := EdJournalFailed + 1; End;
    { Startup purge: nothing on disk can belong to a live exchange, because no
      pump was running to serve it. Responses are purged here but NOT in
      CleanupMCPServer(0) -- on shutdown a client may still be reading one. }
    CleanupOrphanRequests(0);
    CleanupOrphanResponses(0);
    CleanupOrphanProgress(0);

    { Script globals outlive a stop and a redeploy, but a design object    }
    { held in one does not: MEASURED, the first symbol write after a       }
    { relaunch read CurrentPartID off the old LastCreatedLibComponent and  }
    { stopped the loop on "Undeclared identifier". Start with none held.   }
    LastCreatedLibComponent := Nil;
    LastCreatedLibComponentName := '';
    LastCreatedLibDocAddr := 0;
    JsonIdxDoc0 := ''; JsonIdxDoc1 := ''; JsonIdxDoc2 := ''; JsonIdxDoc3 := '';
    JsonIdx0 := ''; JsonIdx1 := ''; JsonIdx2 := ''; JsonIdx3 := '';
    JsonIdxNext := 0;
    JsonNestedSeen := '';

    Running := True;
    PumpStopPath := WorkspaceDir + 'stop';
    If FileExists(PumpStopPath) Then DeleteFile(PumpStopPath);

    PumpIdleCount := 0;
    PumpLastActivityMs := GetTickCount;
    PumpInTick := False;
    PumpFinalised := False;
    PumpQuitting := False;
    PumpTicked := False;
    PumpWakeSeen := False;
    PumpWakeMissed := False;
    PumpWokenTick := False;
    PumpLastStatsTick := GetTickCount;

    StatusStartTick := GetTickCount;
    StatusRequestCount := 0;
    StatusLastCommand := '';
    StatusTotalAltiumMs := 0;

    { The timer only ticks while the form is visible, so this is not just  }
    { cosmetic: showing the dashboard is what starts the pump running.     }
    ShowStatusForm(0);
    Try
        WriteFileContent(WorkspaceDir + WAKE_READY_FILE,
            '{"caption":"EDA Agent MCP","button":"eda_wake"}');
    Except { fallback timer still serves requests if marker cannot be written } End;
    UpdateStatusHeader('idle');
    UpdateStatsLine(0, 0, 0, AutoShutdownMs Div 1000);
    AppendLog(FormatLogStamp(0) + ',0,_session_start,version=' + SCRIPT_VERSION
              + ',protocol=' + IntToStr(PROTOCOL_VERSION));

    PumpInterval := PollIntervalActiveMs;
    Armed := False;
    Try
        tmr_Poll.Interval := PumpInterval;
        tmr_Poll.Enabled := True;
    Except { read back below } End;
    { Read back: an arm that raised inside the Try used to leave a session }
    { that logged _session_start and then served nothing, with no sign.    }
    Try Armed := tmr_Poll.Enabled; Except Armed := False; End;
    If Not Armed Then
    Begin
        AppendLog(FormatLogStamp(0) + ',0,_arm_failed,the poll timer did not start');
        UpdateStatusHeader('poll timer did not start');
    End;
End;


{..............................................................................}
{ Closing the dashboard ends the session.                                      }
{                                                                              }
{ Defined here, at the end of the unit, because it finalises the pump and      }
{ DelphiScript has no forward declarations. A DFM handler binds by name        }
{ anywhere inside the form's own unit, so the position costs nothing.          }
{                                                                              }
{ Finalises INLINE rather than just clearing Running: the form hides as it     }
{ closes, a hidden form's timer stops, and the tick that would otherwise have  }
{ written _session_end and cleared the IPC files would never run.              }
{..............................................................................}

Procedure StatusFormClose(Sender : TObject; Var Action : TCloseAction);
Begin
    Try FinalisePump(0); Except End;
End;
