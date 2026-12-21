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


def test_the_sponsor_and_copy_buttons_restore_the_icon_font_after_show():
    restore = _body("RestoreActionIconFont")
    assert "Btn.Font.Name := 'Segoe MDL2 Assets';" in restore
    assert "Btn.Font.Charset := 0;" in restore

    _, shown = _body("ShowStatusForm").split("StatusForm.Show;", 1)
    for button in ("btn_SponsorHeart", "btn_CopyLog", "btn_CopyCmd"):
        assert f"RestoreActionIconFont({button});" in shown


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
