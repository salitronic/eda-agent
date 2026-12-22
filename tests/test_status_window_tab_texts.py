# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""The status window's Copy tips, tab hint and Perf header.

The Copy buttons show only an icon, so each needs a tip before the first
click. The Perf tab lists one row per command in the order the commands
first ran, so it cannot share the Log tab's "newest at top" hint.
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PAS = (ROOT / "scripts" / "altium" / "StatusForm.pas").read_text(encoding="utf-8")


def _body(name):
    match = re.search(r"\n(?:Procedure|Function) " + name + r"\b.*?\nEnd;", PAS, re.S)
    assert match, name
    return match.group(0)


def _translated(text):
    return f"Else If Text = '{text}' Then Result := " in PAS


def test_every_copy_button_has_a_tip_before_the_first_click():
    tips = _body("ApplyTips")
    assert "SetTip(btn_CopyCmd, 'Copy startup command')" in tips
    tab = _body("ApplyTabTexts")
    assert "SetTip(btn_CopyLog, 'Copy performance data')" in tab
    assert "SetTip(btn_CopyLog, 'Copy log')" in tab


def _icon_controls():
    dfm = (ROOT / "scripts" / "altium" / "StatusForm.dfm").read_text(encoding="utf-8")
    found, current = {}, None
    for line in dfm.splitlines():
        opened = re.match(r"\s*object (\w+): (\w+)", line)
        if opened:
            current = opened.groups()
        elif "Font.Name = 'Segoe MDL2 Assets'" in line:
            found[current[0]] = current[1]
    return found


def test_every_icon_control_restores_the_icon_font_after_show():
    helpers = {"TPanel": "RestoreActionIconFont", "TLabel": "RestoreIconLabelFont"}
    for helper in helpers.values():
        assert ".Font.Name := 'Segoe MDL2 Assets';" in _body(helper)
        assert ".Font.Charset := 0;" in _body(helper)

    controls = _icon_controls()
    assert len(controls) >= 14
    restore = _body("RestoreIconFonts")
    for name, kind in controls.items():
        assert f"{helpers[kind]}({name});" in restore

    _, shown = _body("ShowStatusForm").split("StatusForm.Show;", 1)
    assert "RestoreIconFonts(0);" in shown


def test_only_the_chosen_option_is_filled():
    for name, fill in (("PaintOption", "BLUE"), ("PaintWarnOption", "AMBER")):
        chosen, other = _body(name).split("Else", 1)
        assert f"Pnl.Color := COLOR_ACCENT_{fill};" in chosen
        assert "Pnl.Color := COLOR_BG_BASE;" in other
        assert "Pnl.Font.Color := COLOR_TEXT_MUTED;" in other


def test_perf_tab_has_its_own_hint():
    tab = _body("ApplyTabTexts")
    assert "UiText('in order first run')" in tab
    assert "UiText('newest at top')" in tab
    assert "ApplyTabTexts(0)" in _body("ShowTab")
    assert "ApplyTabTexts(0)" in _body("ApplyStaticCaptions")


def test_perf_header_is_translated_and_names_its_unit():
    header = _body("PerfHeader")
    for text in ("command", "N", "avg ms", "max ms"):
        assert f"UiText('{text}')" in header
        assert _translated(text)


def test_new_texts_have_chinese():
    for text in ("Copy log", "Copy performance data", "Copy startup command",
                 "in order first run"):
        assert _translated(text), text


def test_perf_rows_line_up_with_the_header():
    # The rows pad by characters and the header by half columns; each
    # header column must end where the row's column ends.
    widths = [int(w) for w in re.findall(r"Pad(?:Left|Right)\([^,]+, (\d+)\)",
                                         _body("FormatPerfLine"))]
    ends = [sum(widths[:i + 1]) * 2 for i in range(len(widths))]
    header = _body("PerfHeader")
    halves = [int(h) for h in re.findall(r"PadToHalfColumn\([^,]+, (\d+)", header)]
    assert halves == ends


def test_a_chinese_character_takes_one_and_a_half_columns():
    halves = _body("HalfColumns")
    assert "Result := Result + 3" in halves
    assert "Result := Result + 2" in halves
