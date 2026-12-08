# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Which backends and toolsets a server can serve.

Kept apart from the tools package, which imports every tool module, so
the server can name its surface before it registers a single tool.
"""

# Recognised backends. "altium" is the default and stays the full historical
# suite; "kicad" exposes only the KiCad-native tools; "easyeda" drives
# EasyEDA Pro through its extension API; "both" unions Altium and KiCad for
# the rare user who drives both EDA tools from one server.
#
# "both" deliberately does NOT include easyeda. It exists for the two
# desktop tools a user is likely to run side by side, and quietly widening
# it would change what an existing setting means.
BACKENDS = ("altium", "kicad", "easyeda", "both")
DEFAULT_BACKEND = "altium"

# "full" advertises every tool. "minimal" registers them all internally
# but advertises only tool_catalog + tool_invoke, for MCP clients that
# cap tool count or stall serializing hundreds of schemas at startup.
# See eda_agent.tools.registry for why this beats merging tools into
# generic dispatchers.
TOOLSETS = ("full", "minimal")
DEFAULT_TOOLSET = "full"
