# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Altium localization settings select the status window's startup language."""

from eda_agent.config import _status_window_language_from_preferences


def test_localization_disabled_uses_english():
    assert _status_window_language_from_preferences(
        {
            "Use Localized Resources": "1",
            "Use Localized Dialogs": "1",
            "Use System Locale Language": "0",
        },
        "zh-CN",
    ) == "en"


def test_enabled_system_simplified_chinese_uses_chinese():
    assert _status_window_language_from_preferences(
        {"Use Localized Resources": "1", "Use System Locale Language": "1"},
        "zh-CN",
    ) == "zh"


def test_enabled_system_locale_follows_altium_with_localized_menus_off():
    assert _status_window_language_from_preferences(
        {"Use Localized Resources": "0", "Use System Locale Language": "1"},
        "zh-CN",
    ) == "zh"


def test_enabled_system_unsupported_locale_falls_back_to_english():
    assert _status_window_language_from_preferences(
        {"Use Localized Resources": "1", "Use System Locale Language": "1"},
        "ja-JP",
    ) == "en"


def test_explicit_language_overrides_system_locale():
    assert _status_window_language_from_preferences(
        {
            "Use Localized Resources": "1",
            "Use System Locale Language": "0",
            "Localized Resources Language": "zh-Hans",
        },
        "en-US",
    ) == "zh"


def test_unknown_explicit_language_falls_back_to_english():
    assert _status_window_language_from_preferences(
        {
            "Use Localized Resources": "1",
            "Use System Locale Language": "0",
            "Localized Resources Language": "fr-FR",
        },
        "zh-CN",
    ) == "en"
