# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Application-level tools for Altium Designer MCP Server."""

import asyncio
import functools
import os
import re
import sys
import unicodedata
from typing import Any, Optional
from .. import __version__ as _mcp_server_version
from ..bridge import get_bridge, AltiumNotRunningError
from ..bridge.exceptions import AltiumCommandError, AltiumTimeoutError
from ..cli import get_bundled_scripts_path
from .datasheet_hints import DATASHEET_RULES
from ..atomicfile import replace_with_retry
from .. import updates


_VERSION_RE = re.compile(r"SCRIPT_VERSION\s*=\s*'([^']+)'")

_SESSION_REMINDER = {
    "__DATASHEET_FIRST__": (
        "For this session: a device-related claim (pin function, "
        "pin number, rating, package, polarity, register, timing, "
        "threshold, behaviour, footprint pad map) rests on the "
        "manufacturer datasheet, fetched and cited before the "
        "answer, rather than on Comment / Description / Value, "
        "distributor copy or earlier-turn memory. WebSearch and "
        "WebFetch the manufacturer PDF, then answer with a "
        "section or page citation."
    ),
    "title": "Datasheet discipline before device-related claims",
    "rule": (
        "For a question that touches a real device (IC, sensor, "
        "regulator, MOSFET, connector, passive, anything), the "
        "manufacturer datasheet is the only authoritative source. "
        "Symbol metadata can be wrong, distributor pages can be "
        "wrong, your own prior-turn memory can be wrong. The "
        "datasheet is ground truth. Tool responses that surface "
        "component information carry a `_datasheet_guidance` "
        "block, treat it as a checklist, not an FYI."
    ),
    "datasheet_rules": DATASHEET_RULES,
}

# The reminder is about 750 tokens. app_ping and app_attach carry it on
# their first call in this server and then on every Nth call between
# them, so a long session still sees it now and then without paying for
# it on every health check. EDA_AGENT_REMINDER_EVERY sets N; 1 sends it
# every time.
_REMINDER_EVERY_ENV = "EDA_AGENT_REMINDER_EVERY"
_REMINDER_EVERY_DEFAULT = 10
_reminder_calls = 0


def _reminder_every() -> int:
    raw = (os.environ.get(_REMINDER_EVERY_ENV) or "").strip()
    try:
        every = int(raw) if raw else _REMINDER_EVERY_DEFAULT
    except ValueError:
        every = _REMINDER_EVERY_DEFAULT
    return max(every, 1)


def _with_session_reminder(reply: dict[str, Any]) -> dict[str, Any]:
    """Add ``_system_reminder`` to ``reply`` when this call is due one."""
    global _reminder_calls
    _reminder_calls += 1
    if (_reminder_calls - 1) % _reminder_every() == 0:
        reply["_system_reminder"] = _SESSION_REMINDER
    return reply


def _reports_update(fn):
    """Add ``update`` to a reply when the daily check found a newer
    eda-agent, so a session hears of it from the tools it calls first.
    Read from the last check only; never waits on the network."""
    @functools.wraps(fn)
    async def wrapper(*args, **kwargs):
        reply = await fn(*args, **kwargs)
        try:
            news = updates.notice()
        except Exception:  # noqa: BLE001  news never breaks a ping
            news = None
        if news and isinstance(reply, dict):
            reply["update"] = news
        return reply
    return wrapper


def _screen_capture_warning() -> Optional[str]:
    """Say which Python lacks the screen capture packages, when one does:
    a server started from another Python than the one updated reads the
    screen through nothing, and app_screenshot is the first to find out."""
    if os.name != "nt":
        return None
    try:
        from ..ui import ocr
        if ocr.available():
            return None
    except Exception:  # noqa: BLE001  a warning never breaks a ping
        pass
    return (f"screen capture is off: pywin32 or Pillow is missing from the "
            f"Python that runs this server ({sys.executable}). Install them "
            f"with: \"{sys.executable}\" -m pip install pywin32 Pillow")


def _bundled_script_version() -> Optional[str]:
    """Read SCRIPT_VERSION from the bundled Main.pas.

    Deliberately NOT cached: install-scripts can replace the bundle while
    this server keeps running, and a cached value then reports a false
    version mismatch (or false match) until the server restarts. The read
    is one small file on demand.

    Returns None if the file can't be found or parsed, in which case we
    skip the stale-cache comparison and just report whatever Altium
    reported.
    """
    try:
        main_pas = get_bundled_scripts_path() / "Main.pas"
        text = main_pas.read_text(encoding="utf-8", errors="replace")
    except OSError:  # no bundle to compare against; see the docstring
        return None
    m = _VERSION_RE.search(text)
    return m.group(1) if m else None


def _bundled_script_path() -> Optional[str]:
    """The Main.pas that _bundled_script_version reads, as a string."""
    return str(get_bundled_scripts_path() / "Main.pas")


def _folder_of(file_path: str) -> str:
    """A file's folder, comparable across slash style, case and WSL mounts."""
    text = str(file_path).replace("\\", "/")
    mounted = re.match(r"^/mnt/([A-Za-z])/(.*)$", text)
    if mounted:
        text = f"{mounted.group(1)}:/{mounted.group(2)}"
    return text.rsplit("/", 1)[0].rstrip("/").lower()


def _script_location(loaded: Any) -> tuple[Optional[bool], list[str]]:
    """Whether Altium's open script project is one this server compares with.

    ``loaded`` is the list of open Altium_API.PrjScr paths the running
    script reports, or None when it predates reporting them. The folders
    this server knows are the bundled scripts (what version_match reads)
    and the install-scripts destination. Neither answer changes
    version_match: it still describes the bundled Main.pas.
    """
    if not isinstance(loaded, list) or not loaded:
        return None, []
    from ..cli import get_default_scripts_dest

    bundled = _bundled_script_path()
    known = {_folder_of(str(get_default_scripts_dest() / "Main.pas"))}
    if bundled:
        known.add(_folder_of(bundled))
    match = any(_folder_of(str(p)) in known for p in loaded)
    warnings = []
    if not match:
        warnings.append(
            f"Altium has the script project open from {', '.join(map(str, loaded))}, "
            f"but SCRIPT_VERSION was compared against {bundled}. version_match "
            f"describes that file, not the script Altium loaded.")
    if len(loaded) > 1:
        warnings.append(
            f"{len(loaded)} Altium_API.PrjScr projects are open in Altium "
            f"({', '.join(map(str, loaded))}); only one of them runs the bridge.")
    return match, warnings


#: What clears Altium's compiled-unit cache. Re-running StartMCPServer does
#: not recompile an edited unit, and restarting Altium was measured not to
#: either, because Altium reopens the script project with its compiled units.
RELOAD_STEP = ("close the script project in Altium's Projects panel (right-click Altium_API.PrjScr, Close Project), reopen it and run StartMCPServer")


#: What helps when the script Altium runs is the newer side: this server was
#: started from an older install than the scripts Altium has open.
SERVER_STEP = ("Start this server from the install those scripts came from, "
               "or update this one, then restart the MCP client (in an "
               "editor: reload the window)")


def _newer(running: str, bundled: str) -> bool:
    """Whether the running SCRIPT_VERSION is later than the bundled one.

    Versions are dotted numbers (2026.11.26.1). One that is not reads as
    not newer, and the caller keeps the stale-cache message.
    """
    try:
        return ([int(x) for x in running.split(".")]
                > [int(x) for x in bundled.split(".")])
    except ValueError:
        return False


def _unit_stamp_check(bridge: Any, loaded: Any) -> tuple[dict, list[str]]:
    """Compare each unit's running stamp with the files Altium loaded.

    Returns the fields for app_ping and any warning. A script too old to
    report stamps, or one run from unstamped repository files, says so
    rather than passing as current.
    """
    from pathlib import Path

    from ..cli import get_default_scripts_dest
    from ..script_stamps import stale_units

    try:
        reported = bridge.send_command("application.get_unit_stamps", timeout=3.0)
    except Exception:                            # noqa: BLE001 - older script
        return {"unit_stamps": None}, []
    if not isinstance(reported, dict):
        return {"unit_stamps": None}, []
    folders = [Path(str(p)).parent for p in (loaded or []) if p]
    folders.append(get_default_scripts_dest())
    folder = next((f for f in folders if (f / "Main.pas").is_file()), None)
    if folder is None:
        return {"unit_stamps": reported, "stale_units": None}, []
    stale, unstamped = stale_units(reported, folder)
    warnings = []
    if stale:
        warnings.append(
            f"Altium is still running an older compile of {', '.join(stale)} "
            f"than the files in {folder}. To recompile, {RELOAD_STEP}. An "
            f"'Undeclared identifier' naming something those units define is "
            f"this, not a code bug.")
    return {"unit_stamps": reported, "stale_units": stale,
            "unstamped_units": unstamped, "stamps_compared_with": str(folder)}, warnings


def _server_workspace_dir() -> str:
    """The folder this server writes its requests to, or '' unknown."""
    try:
        from ..config import get_config
        return str(get_config().workspace_dir)
    except Exception:                              # noqa: BLE001
        return ""


def _other_servers() -> tuple[list, Optional[str]]:
    """Other eda-agent servers on this workspace, and the warning for them."""
    from .. import server_registry
    from ..config import get_config

    try:
        found = server_registry.others(get_config().workspace_dir)
    except Exception:                            # noqa: BLE001 - a warning only
        return [], None
    return found, server_registry.duplicate_warning(found)


def register_meta_tools(mcp):
    """Register the backend-agnostic discovery/dispatch pair.

    These are deliberately NOT part of register_application_tools. They
    describe the tool surface itself rather than Altium, so every backend
    needs them: the KiCad backend previously had no tool_catalog at all,
    which also made the minimal toolset impossible there.
    """

    # FastMCP.list_tools builds a protocol object for every schema. Search
    # the live registrations directly instead. Minimal mode uses ToolRegistry.
    manager = getattr(mcp, "_tool_manager", None)

    async def known_tool(name: str) -> bool:
        if name in (getattr(mcp, "hidden", None) or {}):
            return True
        if manager is not None:
            return manager.get_tool(name) is not None
        if hasattr(mcp, "get"):
            return mcp.get(name) is not None
        return any(t.name == name for t in await mcp.list_tools())

    @mcp.tool()
    async def tool_catalog(
        category: str = "",
        maturity: str = "",
        interaction: str = "",
        query: str = "",
        with_description: bool = False,
        with_schema: bool = False,
        limit: Optional[int] = None,
        offset: int = 0,
    ) -> dict[str, Any]:
        """Find tools. Start with limit=0 for category counts only.

        All filters combine. query matches part of a name or description,
        ignoring case. Categories include core (cross-editor tools),
        application, project, library, generic, schematic, pcb, audit, design,
        simulation, routing, meta, parts, altium365 and kicad.
        maturity is offline, simulator or live_only. interaction is readonly,
        silent, modal (blocking dialog) or partial (job left incomplete).

        count and categories cover all matches. tools lists up to limit
        matches (default all) by category then name. Pass next_offset as
        offset to continue. with_description adds summaries. with_schema
        adds parameters and required names for pages of at most 40 tools.
        """
        from .metadata import tool_metadata

        _SCHEMA_CAP = 40

        from .folds import reach_of

        if offset < 0 or (limit is not None and limit < 0):
            return {"error": "limit and offset must be non-negative"}
        tools = list(manager.list_tools() if manager is not None else await mcp.list_tools())
        # Members of a family tool and single-item tools are not
        # advertised; they are listed with how to reach them.
        tools += list((getattr(mcp, "hidden", {}) or {}).values())
        q = query.lower().strip()
        matches = []
        cat_counts: dict[str, int] = {}
        for t in tools:
            if q and q not in t.name.lower() and q not in (t.description or "").lower():
                continue
            md = tool_metadata(t.name)
            if category and md["category"] != category:
                continue
            if maturity and md["maturity"] != maturity:
                continue
            if interaction and md["interaction"] != interaction:
                continue
            cat_counts[md["category"]] = cat_counts.get(md["category"], 0) + 1
            if limit != 0:
                matches.append((md, t))

        count = sum(cat_counts.values())
        matches.sort(key=lambda pair: (pair[0]["category"], pair[0]["name"]))
        page = matches[offset:None if limit is None else offset + limit]
        out = []
        for rec, t in page:
            reach = reach_of(t.name)
            if reach:
                rec["reach"] = reach
            if with_description:
                desc = (t.description or "").strip()
                rec["description"] = desc.split("\n", 1)[0][:200]
            if with_schema and len(page) <= _SCHEMA_CAP:
                # ToolSpec computes inputSchema on access. Only build
                # schemas the caller will actually receive.
                schema = getattr(t, "parameters", None)
                if schema is None:
                    schema = getattr(t, "inputSchema", None) or {}
                rec["parameters"] = schema.get("properties", {})
                rec["required"] = schema.get("required", [])
            out.append(rec)
        result: dict[str, Any] = {
            "count": count,
            "categories": dict(sorted(cat_counts.items())),
            "tools": out,
        }
        if out and offset + len(out) < count:
            result["next_offset"] = offset + len(out)
        if with_schema and len(out) > _SCHEMA_CAP:
            result["schema_omitted"] = (
                f"{len(out)} tools on this page, over the {_SCHEMA_CAP} cap; "
                f"narrow with category/query or use limit={_SCHEMA_CAP}")
        return result

    @mcp.tool()
    async def tool_invoke(name: str, arguments: Optional[dict] = None) -> dict[str, Any]:
        """Run a registered tool by name, including hidden tools.

        First call tool_catalog(query="<name>", with_schema=True). Use its
        parameters and required names to build the arguments dict. Names
        can differ between backends.

        Returns tool and result, or error for an unknown name or failed
        call. A tool can also report errors inside result.
        """
        import json as _json

        if not await known_tool(name):
            return {"error": f"unknown tool: {name}"}
        # Prevent self-recursion; tool_catalog is fine to invoke.
        if name == "tool_invoke":
            return {"error": "tool_invoke cannot invoke itself"}
        from ..bridge.altium_bridge import name_tool_call
        name_tool_call(name)
        try:
            result = await mcp.call_tool(name, arguments or {})
        except Exception as e:  # noqa: BLE001 - surface as data, not a crash
            return {"error": f"{name} failed: {e}", "tool": name}
        # FastMCP returns a list of content items; unwrap the tool's dict.
        content = result[0] if isinstance(result, tuple) else result
        if isinstance(content, list) and content and hasattr(content[0], "text"):
            try:
                out = {"tool": name, "result": _json.loads(content[0].text)}
            except (ValueError, TypeError):
                out = {"tool": name, "result": content[0].text}
        else:
            out = {"tool": name, "result": content}
        from .folds import FOLDED_BATCH
        if name in FOLDED_BATCH:
            out["note"] = (f"{name} is now {FOLDED_BATCH[name]}(items=[...]), "
                           "which runs the same handler")
        return out


async def _run_declared_menu(bridge, menu_path: str, expect_dialog: str = "") -> dict:
    """Run a menu path through the command Altium's menu files give it.

    The focused document picks the menu bar, because "Tools|Teardrops"
    exists on a board and not on a schematic.
    """
    import asyncio

    from ..safety import refuse_process
    from ..ui import altium_menus

    active = await bridge.send_command_async(
        "application.get_active_document", {})
    editor = str((active or {}).get("document_kind") or "").upper() \
        if isinstance(active, dict) else ""
    loop = asyncio.get_running_loop()
    item = await loop.run_in_executor(
        None, altium_menus.resolve, menu_path, editor)
    if item is None:
        near = await loop.run_in_executor(
            None, lambda: altium_menus.nearest(menu_path, editor, 8))
        return {"success": False, "dispatched": False,
                "error": "UNMAPPED_MENU_PATH", "menu_path": menu_path,
                "editor": editor or None,
                "reason": (f"{menu_path!r} is not in the "
                           f"{editor or 'focused'} editor's menus as Altium "
                           f"declares them"),
                "nearest": near,
                "next_step": ("an item Altium builds while it runs, such as one "
                              "that names the open project (Validate PCB Project "
                              "<name>), is in no menu file: app_menu with "
                              "how=\"click\" (app_click_menu) clicks the real "
                              "menu, and with list_only it lists what the menu "
                              "holds now")}
    refusal = refuse_process(item.command)
    if refusal is not None:
        return {"success": False, "dispatched": False,
                "error": "REFUSED_BY_POLICY", "reason": refusal,
                "menu_path": "|".join(item.path), "command": item.command}
    params = "|".join(p.strip() for p in item.params.split("|") if p.strip())
    params = "|".join("=".join(s.strip() for s in p.split("=", 1))
                      for p in params.split("|") if p)
    component_links = (
        item.command.casefold() == "workspacemanager:documentoptions"
        and "action=componentlinking" in params.casefold().split("|")
    )
    if component_links and editor != "PCB":
        return {"success": False, "dispatched": False, "error": "FOCUS_PCB_REQUIRED",
                "menu_path": menu_path, "next_tool": "pcb_focus_board"}
    out = {"success": True, "dispatched": True, "outcome_verified": False,
           "menu_path": "|".join(item.path), "editor": editor,
           "command": item.command, "params": params,
           "shortcut": item.shortcut or None}
    arguments = {"process": item.command, "params": params}
    if component_links and active.get("file_path"):
        arguments["target_document"] = active["file_path"]
    try:
        result = await bridge.send_command_async("generic.run_process", arguments)
    except AltiumTimeoutError as exc:
        # An explicit title takes precedence over automatic recognition.
        # The caller checks it for both built-in and installed menu paths.
        if expect_dialog:
            raise
        details = exc.details or {}
        report = details.get("dialogs") or {}
        dialogs = report.get("dialogs") or []
        if not (component_links and details.get("dialog_for_request")
                and report.get("blocked") and len(dialogs) == 1):
            raise
        title = dialogs[0].get("title") or ""
        if not title.casefold().startswith("edit component links"):
            raise
        return {**out, "status": "awaiting_dialog", "dialog_title": title,
                "awaiting_dialog": True, "dialog": title,
                "next_tool": "app_list_open_dialogs"}
    if isinstance(result, dict) and result.get("success") is False:
        return result
    out["note"] = ("Altium does not report whether a dispatched process "
                   "took effect. Read the result back.")
    if isinstance(result, dict):
        out["bridge"] = result
    return out


# The bridge request reaches the scripts as 8-bit text: a character above
# U+00FF (the ohm sign, the Greek mu, the Unicode minus) arrives as "?".
# The value engine reads these as R, u and -, so they are folded here.
_VALUE_GROUPING = "    "
_VALUE_FOLD = {"Ω": "R", "Ω": "R", "μ": "u", "µ": "u",
               "−": "-", chr(0x2013): "-", "°": "", "º": ""}


def fold_value_text(text: str) -> str:
    """A value string folded to what the scripts can receive (ASCII for the
    symbols the value engine knows). Grouping spaces go BEFORE NFKC, which
    would turn them into plain spaces, and a plain space ends a value."""
    t = text or ""
    for ch in _VALUE_GROUPING:
        t = t.replace(ch, "")
    t = unicodedata.normalize("NFKC", t)
    return "".join(_VALUE_FOLD.get(ch, ch) for ch in t)


# SI form of a value, per kind: the prefixes the value engine allows for
# it (largest first), and whether the unit is always written. Resistors take
# no milli or micro (the engine writes 0R005), capacitors no milli, volts and
# amperes no kilo, so the SI form keeps to the same letters.
_SI_PREFIXES = {
    "ohm": (("G", 9), ("M", 6), ("k", 3), ("", 0)),
    "farad": (("", 0), ("u", -6), ("n", -9), ("p", -12)),
    "henry": (("", 0), ("m", -3), ("u", -6), ("n", -9)),
    "volt": (("", 0), ("m", -3), ("u", -6), ("n", -9)),
    "ampere": (("", 0), ("m", -3), ("u", -6), ("n", -9)),
    "percent": (("", 0),),
    "ppm": (("", 0),),
    "celsius": (("", 0),),
}
_SI_UNIT = {"ohm": "", "farad": "F", "henry": "H", "volt": "V", "ampere": "A",
            "percent": "%", "ppm": "ppm", "celsius": "C"}
_SI_UNIT_ALWAYS = ("volt", "ampere", "percent", "ppm", "celsius")
_KIND_ALIASES = {"r": "ohm", "c": "farad", "l": "henry", "v": "volt",
                 "a": "ampere", "%": "percent"}


def si_value_text(value: str, kind: str, with_unit: bool) -> Optional[str]:
    """``value`` (an exact decimal in the base unit) written with a decimal
    point and an SI prefix, or None for a kind it does not know. Exact: the
    digits are moved, never rounded. Resistors never carry a unit; volts,
    amperes, %, ppm and degrees C always do, farads and henries only
    ``with_unit``."""
    from decimal import Decimal, InvalidOperation, localcontext
    k = _KIND_ALIASES.get((kind or "").strip().lower(), (kind or "").strip().lower())
    if k not in _SI_PREFIXES:
        return None
    try:
        d = Decimal(str(value).strip())
    except InvalidOperation:
        return None
    letter, power = _SI_PREFIXES[k][-1]
    for cand, p in _SI_PREFIXES[k]:
        if d == 0 or abs(d) >= Decimal(1).scaleb(p):
            letter, power = cand, p
            break
    # Enough digits for any value: the default 28 would round a long one.
    with localcontext() as ctx:
        ctx.prec = len(d.as_tuple().digits) + 30
        mantissa = format(d.scaleb(-power).normalize(), "f")
    unit = _SI_UNIT[k] if (k in _SI_UNIT_ALWAYS or with_unit) else ""
    return f"{mantissa}{letter}{unit}"


def register_application_tools(mcp):
    """Register application tools with the MCP server."""

    @mcp.tool()
    async def app_find_menu_command(query: str, editor: str = "",
                                    limit: int = 20) -> dict[str, Any]:
        """Search every Altium menu item and the command behind it.

        Read from Altium's own menu definitions in its install, so it
        answers without Altium's window, in any language Altium ships
        (words may be English, 中文, 日本語, Deutsch, ...). Each hit gives
        the menu ``path`` (English), the ``command`` and ``params`` it
        runs, and its ``shortcut``. Run one with ``app_run_menu`` (no
        menu walk) or ``app_click_menu`` (the real menu).

        Args:
            query: words to find, all of which must match.
            editor: PCB, SCH, PCBLIB or SCHLIB; empty searches all four.
            limit: how many hits to return.
        """
        import asyncio

        from ..ui import altium_locale, altium_menus

        loop = asyncio.get_running_loop()
        hits = await loop.run_in_executor(
            None, lambda: altium_menus.search(query, editor, limit))
        install = altium_locale.install_dir()
        return {"success": True, "query": query, "editor": editor or None,
                "count": len(hits), "hits": hits,
                "install": str(install) if install else None}

    @mcp.tool()
    async def app_get_status() -> dict[str, Any]:
        """Check if Altium Designer is running and get status information.

        Returns information about the Altium Designer process including:
        - Whether Altium is running
        - Process ID
        - Executable path
        - Whether the MCP bridge is attached

        More than one Altium. ``candidate_count`` and ``candidate_pids``
        list every instance, and ``selected_by`` says how ``pid`` was
        chosen: the instance owning the bridge's status window, or the
        only one with a visible window. When neither decides it, ``pid``
        is None, ``ambiguous`` is True and ``reason`` explains, and every
        UI tool refuses rather than read the wrong process's dialogs.

        More than one eda-agent server. ``other_servers`` lists the other
        servers recorded on this workspace (pid and start time), and
        ``warnings`` says so when there are any. A warning only: several
        sessions at once are allowed, and nothing is stopped.

        Returns:
            Dictionary with status information
        """
        bridge = get_bridge()
        status = dict(bridge.get_altium_status())
        servers, warning = _other_servers()
        status["other_servers"] = servers
        if warning:
            status.setdefault("warnings", []).append(warning)
        return status

    @mcp.tool()
    @_reports_update
    async def app_context() -> dict[str, Any]:
        """Where you are, in one call. Run this before anything else.

        Reports the facts behind most "why didn't that work": which
        document is focused and its kind (most tools act on it, and a
        pcb_ tool aimed at a focused library can act on another board);
        whether the running script matches the deployed one (a deployed
        fix does nothing until reloaded); what is unsaved; and whether
        the bridge answers at all.

        It cannot tell which library component is current; if a lib_add_*
        call lands somewhere unexpected, set it with
        ``lib_set_current_component``.

        ``active_document`` is the document really in front, read without
        moving the focus; ``session_document`` is the one this session's
        commands run on (Altium puts it back in front before each), '' when
        the session has none yet.

        Returns:
            ``{"backend", "bridge_answering", "script_version_match",
            "running_script_version", "deployed_script_version",
            "altium_version", "active_document", "session_document",
            "open_document_count", "unsaved": [paths], "warnings",
            "next_step"}``.

            ``warnings`` is empty when nothing needs attention.
            ``next_step`` is the single thing worth doing first, or empty.
        """
        bridge = get_bridge()
        warnings: list[str] = []
        next_step = ""

        ping = await app_ping()
        answering = bool(ping.get("success"))
        version_match = bool(ping.get("version_match"))
        if not answering:
            warnings.append(ping.get("message", "the bridge is not answering"))
            next_step = (
                "Start the polling loop: File > Run Script > Altium_API > "
                "Dispatcher.pas > StartMCPServer."
            )
        elif not version_match:
            # Ranked above everything else on purpose. Every other answer
            # below is being produced by code that is not the code on
            # disk, so acting on them can be worse than not asking.
            warnings.append(ping.get("message", "stale script cache"))
            next_step = (
                "Close and reopen Altium_API.PrjScr so Altium recompiles. "
                "Until then the running script is not the deployed one."
            )
        # Where the script project is open from, and other servers on this
        # workspace. Not repeated when the message above already says it.
        already = " ".join(warnings)
        warnings.extend(w for w in ping.get("warnings") or []
                        if w not in already)

        active: dict[str, Any] = {}
        open_count = 0
        unsaved: list[str] = []
        session_doc = ""
        if answering:
            # What is in front now, as the person sees it: asked without
            # this session's document, so the call does not bring that
            # document back over the one someone is working in.
            try:
                active = await bridge.send_command_async(
                    "application.get_active_document", {"front": "true"}) or {}
            except Exception as exc:            # noqa: BLE001
                warnings.append(f"could not read the active document: {exc}")
            try:
                docs = await bridge.send_command_async(
                    "application.get_open_documents") or []
                if isinstance(docs, dict):
                    docs = docs.get("documents", [])
                open_count = len(docs)
                unsaved = [d.get("file_path", "") for d in docs
                           if isinstance(d, dict) and d.get("modified")]
            except Exception as exc:            # noqa: BLE001
                warnings.append(f"could not list open documents: {exc}")

            if not active.get("file_path"):
                warnings.append(
                    "no document is focused, so any tool that acts on the "
                    "focused document has nothing to act on")
            session_doc = str(getattr(bridge, "session_document", "") or "")
            front = str(active.get("file_path") or "")
            if session_doc and front and session_doc.lower() != front.lower():
                warnings.append(
                    f"this session's commands run on {session_doc}, which Altium "
                    f"puts back in front first; {front} is in front now. "
                    "app_set_active_document makes the one in front this "
                    "session's.")
            if unsaved and not next_step:
                next_step = (
                    f"{len(unsaved)} document(s) have unsaved changes. "
                    "app_save_all flushes them, and reports still_dirty.")

        return {
            "backend": "altium",
            "bridge_answering": answering,
            "script_version_match": version_match,
            "running_script_version": ping.get("altium_script_version"),
            "deployed_script_version": ping.get("bundled_script_version"),
            "altium_version": ping.get("altium_version") or "",
            "active_document": active,
            "session_document": session_doc,
            "open_document_count": open_count,
            "unsaved": unsaved,
            "warnings": warnings,
            "next_step": next_step,
        }

    @mcp.tool()
    async def app_attach() -> dict[str, Any]:
        """Connect to a running Altium Designer instance and verify the bridge.

        When EDA_AGENT_ALTIUM_SCRIPT_PROJECT is configured, starts that
        polling script on demand. Open Altium before calling this tool.

        Returns:
            Dictionary with attachment status
        """
        bridge = get_bridge()
        try:
            await asyncio.to_thread(bridge.attach)
            script_loaded = await asyncio.to_thread(bridge.ping)
            return _with_session_reminder({
                "attached": script_loaded,
                "script_loaded": script_loaded,
                "message": "Connected to Altium Designer, script is responding"
                if script_loaded
                else ("The Altium bridge is not responding. Set "
                      "EDA_AGENT_ALTIUM_SCRIPT_PROJECT for on-demand startup "
                      "or run StartMCPServer in Altium."),
            })
        except AltiumNotRunningError as e:
            return _with_session_reminder({
                "attached": False,
                "script_loaded": False,
                "message": str(e),
            })
        except AltiumCommandError as e:
            return _with_session_reminder({
                "attached": False,
                "script_loaded": False,
                "error": e.code,
                "message": str(e),
                "details": e.details,
            })

    @mcp.tool()
    async def app_save_all() -> dict[str, Any]:
        """Flush every dirty Altium document to disk.

        Edit tools change documents in memory only; call this at
        checkpoints (after routing, before DRC, before closing). Detach
        saves too. A library no tool edited is not written (listed in
        ``libraries_left_unedited``); hand edits are not tracked, so save
        those with ``app_save_document``.

        CHECK ``still_dirty``: Altium declines to save, silently, while a
        command is active in the editor, and ``saved`` is false then. Run
        ``app_exit_active_command`` and retry.

        A file marked read-only on disk is not written: it is listed in
        ``read_only_not_saved``, and ``saved`` is false when any of them
        holds edits (``read_only_unsaved``).

        Returns:
            Dict with ``saved``, ``still_dirty``, ``libraries_left_unedited``,
            and a ``reason`` when documents remain unsaved.
        """
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "application.save_all", timeout=60.0
        )
        return result

    @mcp.tool()
    async def app_save_document(file_path: str = "") -> dict[str, Any]:
        """Save ONE open document: ``file_path``, or the focused one.

        ``app_save_all`` writes every open document, so one that cannot
        be written, a sheet in a read-only folder say, stops a save you
        never asked for. This touches only the named document, never
        changes focus and never walks the workspace.

        ``saved`` is measured from the file's age on disk: Altium does
        not report a declined save. ``was_modified`` says whether Altium
        thought there was anything to write, and it misses edits made
        through scripts: a board changed only by this server's tools read
        false and was saved all the same. A save Altium declines while
        a command is active reads ``saved`` false; run
        ``app_exit_active_command`` and retry.

        Args:
            file_path: Absolute path of an open document. Empty saves the
                focused document.

        Returns:
            ``file_path``, ``saved``, ``was_modified`` and a ``reason``
            when it was not saved. NOT_OPEN when the document is not open,
            since only an open document can hold unsaved edits.
        """
        bridge = get_bridge()
        params = {"file_path": file_path} if file_path else {}
        return await bridge.send_command_async(
            "application.save_document", params, timeout=60.0)

    @mcp.tool()
    async def app_exit_active_command() -> dict[str, Any]:
        """Close a transaction a crashed handler left open in Altium.

        The tool for "A command is currently active and save cannot be
        completed at this time", when every save is refused. The state
        lives in Altium, so it survives restarting the polling loop and
        Escape does not clear it; it is left by a handler that died
        mid-transaction. Harmless when nothing is open. It saves nothing:
        run ``app_save_all`` afterwards and check ``still_dirty``.

        Returns:
            Dict reporting whether each server accepted the unwind, plus
            the count of still-modified documents before and after.
        """
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "application.exit_active_command", timeout=30.0
        )
        return result

    async def _resolve_project_dir() -> tuple[Optional[str], Optional[str], Optional[dict]]:
        """Return (project_dir, project_file, error_payload).

        Fetches the focused project's path from the bridge. On failure the
        third element is a ready-to-return error dict and the first two are
        None.
        """
        bridge = get_bridge()
        info = await bridge.send_command_async("project.get_project_path")
        project_dir = (info or {}).get("project_dir")
        if not project_dir:
            return None, None, {
                "error": "no focused project (open a project in Altium first)",
                "checkpoint": None,
            }
        return project_dir, (info or {}).get("project_name", ""), None

    def _checkpoint_store():
        from ..config import get_config
        from ..checkpoint import CheckpointStore
        return CheckpointStore(get_config().workspace_dir / "checkpoints")

    @mcp.tool()
    async def app_close_document(file_path: str,
                                 discard_changes: bool = False) -> dict[str, Any]:
        """Close ONE open document, found by its full path, whatever has focus.

        Unlike closing through the workspace manager, which acts on the
        FOCUSED object, this closes the named document itself. It refuses a
        document that reads modified, and says whether it is really gone
        afterwards. The modified read can miss edits held in the editor, so
        save anything you care about first; a close of an edited document
        may still raise Altium's save prompt.

        Args:
            file_path: the document's full path, as app_list_documents
                reports it.
            discard_changes: close it even when it reads modified, and
                LOSE the unsaved edits: the modified flag is cleared first
                so no save prompt appears. For scratch copies and documents
                Altium changed by merely opening them, never for work. A
                schematic an open project lists may keep the edit in the
                project after its tab closes: ``discarded`` is then false
                and ``project_may_hold_edit`` true; proj_close with
                save=False drops it.

        Returns:
            ``{"closed": bool, "discarded": bool, "project_may_hold_edit":
            bool, "file_path": ...}``; an
            error when the path is not open, or when the document reads
            modified and ``discard_changes`` is not set. Altium 20 cannot
            check that the document closed is the one named; for a path
            with forward slashes the reply then carries ``guard_note``.
        """
        params = {"file_path": file_path}
        if discard_changes:
            params["discard"] = "true"
        return await get_bridge().send_command_async(
            "application.close_document", params, timeout=120.0)

    @mcp.tool()
    async def app_close_opened_documents(dry_run: bool = True,
                                         keep: Optional[list[str]] = None) -> dict[str, Any]:
        """Close the documents this session's commands opened, and no other.

        Each reply names the documents its command loaded that were not
        open before it, and the session keeps that list. This closes the
        ones still open. A document open before (yours, or one another
        session opened) is never on the list, nor is a project. One that
        reads modified is kept and named: save it or close it yourself.

        Args:
            dry_run: Only say what would close (default True).
            keep: Full paths to leave open although this session opened
                them, such as the board still being worked on.

        Returns:
            ``would_close`` (dry run) or ``closed``; ``kept_modified``,
            ``kept``, ``already_closed`` (closed since, dropped from the
            list), ``failed`` (path and reply) and ``remaining`` (what
            stays on the list).
        """
        import os

        from ..bridge.altium_bridge import keep_opened_documents, read_opened_documents
        from ..config import get_config

        workspace = get_config().workspace_dir
        docs = read_opened_documents(workspace)
        out: dict[str, Any] = {"dry_run": dry_run, "would_close" if dry_run else "closed": [],
                               "kept_modified": [], "kept": [], "already_closed": [],
                               "failed": [], "remaining": []}
        if not docs:
            return out
        listed = await get_bridge().send_command_async("application.get_open_documents", {})
        state = {os.path.normcase(str(d.get("file_path") or "")): d
                 for d in listed or [] if isinstance(d, dict)}
        keep_set = {os.path.normcase(k) for k in keep or []}
        for path in docs:
            key = os.path.normcase(path)
            doc = state.get(key)
            if doc is None or not doc.get("loaded", True):
                out["already_closed"].append(path)
            elif key in keep_set:
                out["kept"].append(path)
                out["remaining"].append(path)
            elif doc.get("modified"):
                out["kept_modified"].append(path)
                out["remaining"].append(path)
            elif dry_run:
                out["would_close"].append(path)
                out["remaining"].append(path)
            else:
                try:
                    reply = await get_bridge().send_command_async(
                        "application.close_document", {"file_path": path}, timeout=120.0)
                except Exception as e:  # reported, and the path stays on the list
                    reply = {"closed": False, "error": str(e)}
                if isinstance(reply, dict) and reply.get("closed"):
                    out["closed"].append(path)
                elif "unsaved changes" in str((reply or {}).get("error") or ""):
                    # Modified after all: the list's flag misses some edits.
                    out["kept_modified"].append(path)
                    out["remaining"].append(path)
                else:
                    out["failed"].append({"path": path, "reply": reply})
                    out["remaining"].append(path)
        keep_opened_documents(workspace, out["remaining"])
        return out

    async def _other_open_projects(besides: str) -> list[str]:
        """Projects open in Altium other than ``besides``; empty when the
        list cannot be read, since it only informs the reply."""
        import os
        try:
            reply = await get_bridge().send_command_async("project.get_open_projects", {})
        except Exception:  # noqa: BLE001
            return []
        rows = reply.get("projects", []) if isinstance(reply, dict) else []
        kinds = (".prjpcb", ".prjscr", ".libpkg", ".prjmbd")
        return [path for path in (str(r.get("project_path", "")) for r in rows)
                if path.lower().endswith(kinds)
                and os.path.normcase(path) != os.path.normcase(besides)]

    @mcp.tool()
    async def app_checkpoint(label: str = "", save_first: bool = True,
                             project_path: str = "") -> dict[str, Any]:
        """Snapshot a project so the session can be rolled back.

        Altium saves a copy of each design document in the project folder
        into a content-addressed store under the workspace, an open one as
        it is in the editor; the project file and other files are stored
        as they are on disk. Unchanged files are stored once, and a closed
        document unchanged since the last checkpoint is not opened again.
        Take one before any risky autonomous edit; restore with
        `app_restore_checkpoint`. This is the undo the live bridge otherwise
        lacks.

        Args:
            label: optional human note ("before routing pass").
            save_first: save the project first, so the project file holds
                what Altium holds (default True).
            project_path: the .PrjPcb to snapshot. Left empty, the focused
                project is taken; with several open that may not be the one
                you are editing, so the reply names it and lists the rest.

        Returns:
            The checkpoint manifest summary (id, created, file_count,
            ``not_written``: documents Altium did not copy, with why),
            ``project`` (the one snapshotted) and ``other_open_projects``.
            With ``save_first``, also ``saved``: True when the save
            worked, False with ``save_error`` and a ``note`` when it did
            not.
        """
        import os
        saved: Optional[bool] = None
        save_error = ""
        if not project_path:
            project_dir, project_file, err = await _resolve_project_dir()
            if err:
                return err
        elif os.path.isfile(project_path):
            project_dir, project_file = os.path.split(project_path)
        else:
            return {"error": f"no project file at {project_path}", "checkpoint": None}
        snapshot_of = os.path.join(project_dir or "", project_file or "")
        others = await _other_open_projects(snapshot_of)
        if save_first:
            # THE PROJECT BEING CHECKPOINTED, not the workspace. save_all
            # wrote every open document, other projects' included, to
            # snapshot one (issue #94 reports unrelated sheets rewritten).
            # Both this and the path lookup above take the focused project.
            try:
                from .save_result import not_saved
                save_error = not_saved(await get_bridge().send_command_async(
                    "project.save",
                    {"project_path": project_path} if project_path else {},
                    timeout=60.0,
                ))
                saved = not save_error
            except Exception as exc:  # noqa: BLE001 - reported, not raised
                # Still snapshot the on-disk state: a checkpoint of
                # something beats none. But SAY SO. A checkpoint is a
                # safety net, and one taken after a failed save is
                # missing exactly the in-editor work the caller was
                # protecting.
                saved = False
                save_error = str(exc)
        from pathlib import Path

        from ..checkpoint import take
        store = _checkpoint_store()
        info = await take(get_bridge(), store, Path(project_dir),
                          project_file=project_file or "", label=label)
        result: dict[str, Any] = {"checkpoint": info.summary(), "project": snapshot_of,
                                  "other_open_projects": others}
        if save_first:
            result["saved"] = saved
            if not saved:
                result["save_error"] = save_error
                result["note"] = (
                    "the project save failed, so the project file in this "
                    "checkpoint is the one on disk; the documents are as "
                    "Altium holds them."
                )
        return result

    @mcp.tool()
    async def app_list_checkpoints() -> dict[str, Any]:
        """List saved checkpoints for the current workspace, newest first."""
        store = _checkpoint_store()
        return {"checkpoints": [c.summary() for c in store.list()]}

    @mcp.tool()
    async def app_restore_checkpoint(
        checkpoint_id: str, prune_added: bool = False
    ) -> dict[str, Any]:
        """Restore the focused project's files from a checkpoint.

        Only files that differ from the checkpoint are restored. The
        project is closed WITHOUT SAVING, so edits since the checkpoint
        are dropped, and opened again afterwards. Altium opens each
        changed design document's snapshot and saves it under its own
        name; the project file and other files are put back while the
        project is closed. With `prune_added=True` this is a true revert:
        files created after the checkpoint are deleted; the default leaves
        newer files untouched.

        Args:
            checkpoint_id: id from `app_list_checkpoints`.
            prune_added: delete files absent at checkpoint time (default False).

        Returns:
            {restored, unchanged, removed, missing_blobs, not_restored
            (file: why), not_in_checkpoint, reopened, were_open (the
            project's documents open before; the project reopens with
            none of them open)}.
        """
        import os

        from ..saving import refused, saving_off
        if saving_off():
            return refused("A restore overwrites the project's files.")
        project_dir, project_file, err = await _resolve_project_dir()
        if err:
            return err
        from pathlib import Path

        from ..checkpoint import put_back
        store = _checkpoint_store()
        try:
            return await put_back(
                get_bridge(), store, checkpoint_id, Path(project_dir),
                project_path=os.path.join(project_dir, project_file) if project_file else "",
                prune_added=prune_added)
        except FileNotFoundError as e:
            return {"error": str(e)}

    @mcp.tool()
    async def app_detach() -> dict[str, Any]:
        """Stop the Altium MCP polling loop. Call this when you're finished.

        While the loop runs it holds Altium's scripting engine, so some of
        Altium's own script-backed commands may not respond. This saves
        edited and modified documents, leaves clean ones alone, and stops
        the loop, so detach only when done. With
        EDA_AGENT_ALTIUM_SCRIPT_PROJECT set, the next command starts it
        again. Without it the user must run StartMCPServer (File > Run
        Script) before any more tools work.

        Returns:
            attached False always; stopped True only when Altium answered
            that its loop stopped, with edited_saved and clean_left_alone
            counts. Otherwise stopped False and the reason: the loop may
            still be running.
        """
        bridge = get_bridge()
        reply: Any = None
        reason = ""
        try:
            reply = await bridge.send_command_async("application.stop_server",
                                                    timeout=60.0)
        except Exception as exc:  # noqa: BLE001
            reason = f"{type(exc).__name__}: {exc}"
        bridge.detach()
        if isinstance(reply, dict) and reply.get("stopped") is True:
            out = {"attached": False, "stopped": True,
                   "message": "Detached from Altium Designer and stopped MCP server"}
            for key in ("edited_saved", "clean_left_alone",
                        "saving_off", "not_saved", "saving_note"):
                if key in reply:
                    out[key] = reply[key]
            return out
        if not reason:
            reason = f"Altium did not confirm the stop (reply: {reply!r})"
        return {
            "attached": False,
            "stopped": False,
            "reason": reason,
            "message": ("Detached on this side, but Altium did not confirm its "
                        "polling loop stopped. If it was already stopped this is "
                        "harmless; otherwise app_ping shows it still answering."),
        }

    @mcp.tool()
    @_reports_update
    async def app_ping() -> dict[str, Any]:
        """Check that Altium and its bridge script answer, and that the
        running script is the version on disk. A mismatch or a non-empty
        ``stale_units`` means Altium runs an old compile: close and reopen
        the script project to recompile. Altium NEWER than the bundle is
        this server being the old side; ``message`` says which.

        Returns:
            ``success``, ``mcp_server_version``, ``altium_script_version``,
            ``bundled_script_version`` and ``bundled_script_path``,
            ``version_match``, ``altium_version``, ``message``,
            ``script_projects_open`` and ``script_location_match`` (False:
            Altium loaded scripts from elsewhere), ``loop_workspace_dir``
            (the folder the answering loop takes requests from) and
            ``server_workspace_dir`` (this server's), ``unit_stamps``,
            ``stale_units``, ``unstamped_units``, ``saving_allowed`` (False
            while the dashboard's Saving switch is off), ``other_servers``
            (other eda-agent servers on this workspace) and ``warnings``.
        """
        from ..saving import saving_off
        bridge = get_bridge()
        script_path = _bundled_script_path()
        servers, duplicate = _other_servers()
        warnings: list[str] = [duplicate] if duplicate else []
        capture = _screen_capture_warning()
        if capture:
            warnings.append(capture)
        if not bridge.is_altium_running():
            return {
                "success": False,
                "mcp_server_version": _mcp_server_version,
                "altium_script_version": None,
                "bundled_script_version": _bundled_script_version(),
                "bundled_script_path": script_path,
                "version_match": False,
                "altium_version": "",
                "other_servers": servers,
                "warnings": warnings,
                "message": "Altium Designer is not running",
            }

        result = bridge.ping_with_version()
        bundled = _bundled_script_version()
        if result is None:
            return {
                "success": False,
                "mcp_server_version": _mcp_server_version,
                "altium_script_version": None,
                "bundled_script_version": bundled,
                "bundled_script_path": script_path,
                "version_match": False,
                "altium_version": "",
                "other_servers": servers,
                "warnings": warnings,
                "message": "Altium script is not responding. Run StartMCPServer in Altium_API.PrjScr.",
            }

        altium_ver = result.get("script_version") or ""
        if bundled is None:
            match = False
            msg = "Altium script is responding (bundled version unknown)."
        elif altium_ver == "":
            match = False
            msg = (
                "Altium script is responding but predates version reporting. "
                "Close and reopen Altium_API.PrjScr to pick up the new code."
            )
        elif altium_ver == bundled:
            match = True
            msg = f"Altium script is responding (version {altium_ver})."
        elif _newer(altium_ver, bundled):
            match = False
            msg = (
                f"SERVER OLDER THAN THE SCRIPT: Altium is running version "
                f"{altium_ver}, and this server's bundle is {bundled} "
                f"({script_path}). Reopening the script project changes "
                f"nothing. {SERVER_STEP}."
            )
        else:
            match = False
            msg = (
                f"STALE SCRIPT CACHE: Altium is running version {altium_ver}, "
                f"but the on-disk bundle is {bundled}. To recompile, "
                f"{RELOAD_STEP}."
            )

        loaded = result.get("script_projects")
        location_match, location_warnings = _script_location(loaded)
        warnings = location_warnings + warnings
        if location_match is False:
            msg = f"{msg} {location_warnings[0]}"
        stamp_fields, stamp_warnings = _unit_stamp_check(bridge, loaded)
        warnings = stamp_warnings + warnings
        if getattr(bridge, "in_viewer_mode", bool)():
            viewer = ("Altium is in Viewer mode, usually because its licence "
                      "seat is in use elsewhere: designs can be read but not "
                      "changed or saved.")
            warnings = [viewer] + warnings
            msg = f"{msg} {viewer}"
        if stamp_warnings:
            match = False
            msg = f"{msg} {stamp_warnings[0]}"

        return _with_session_reminder({
            "success": True,
            "mcp_server_version": _mcp_server_version,
            "altium_script_version": altium_ver,
            "bundled_script_version": bundled,
            "bundled_script_path": script_path,
            "version_match": match,
            "altium_version": result.get("altium_version") or "",
            "script_projects_open": loaded if isinstance(loaded, list) else None,
            "script_location_match": location_match,
            # Whose loop answered: the folder it polls, as the script
            # reports it. Empty from a script older than 2026.10.21.
            "loop_workspace_dir": result.get("workspace_dir") or "",
            "server_workspace_dir": _server_workspace_dir(),
            # The dashboard's Saving switch: False means every save is refused.
            "saving_allowed": not saving_off(),
            **stamp_fields,
            "other_servers": servers,
            "warnings": warnings,
            "message": msg,
        })

    @mcp.tool()
    async def app_get_report() -> dict[str, Any]:
        """Report the health of the MCP bridge, workspace, and Altium link.

        One call to diagnose the plumbing without touching the design:
        package version, the script version on disk vs. what Altium has
        compiled, whether Altium is up, the live IPC round-trip time, the
        workspace location, and how many request/response/stop files are
        sitting in it (a backlog of stale request_*.json usually means a
        dead or wedged poller).

        Returns:
            Dictionary with mcp_server_version, bundled_script_version,
            altium_running, altium_script_version, version_match,
            round_trip_ms (None if Altium is down), workspace_dir,
            workspace_exists, and a file_counts breakdown.
        """
        import time
        from ..config import get_config

        bridge = get_bridge()
        ws = get_config().workspace_dir
        ws_exists = ws.exists()

        counts = {"request": 0, "response": 0, "progress": 0, "stop": 0, "other": 0}
        if ws_exists:
            try:
                for entry in ws.iterdir():
                    if not entry.is_file():
                        continue
                    n = entry.name
                    if n.startswith("request_"):
                        counts["request"] += 1
                    elif n.startswith("response_"):
                        counts["response"] += 1
                    elif n.startswith("progress_"):
                        counts["progress"] += 1
                    elif n == "stop":
                        counts["stop"] += 1
                    else:
                        counts["other"] += 1
            except OSError:
                pass

        bundled = _bundled_script_version()
        running = bridge.is_altium_running()
        altium_ver: Optional[str] = None
        match = False
        round_trip_ms: Optional[float] = None
        if running:
            start = time.perf_counter()
            ping = bridge.ping_with_version()
            if ping is not None:
                round_trip_ms = round((time.perf_counter() - start) * 1000.0, 1)
                altium_ver = ping.get("script_version") or ""
                match = bundled is not None and altium_ver == bundled

        return {
            "mcp_server_version": _mcp_server_version,
            "bundled_script_version": bundled,
            "altium_running": running,
            "altium_script_version": altium_ver,
            "version_match": match,
            "round_trip_ms": round_trip_ms,
            "workspace_dir": str(ws),
            "workspace_exists": ws_exists,
            "file_counts": counts,
        }

    @mcp.tool()
    async def app_create_document(
        kind: str,
        file_path: str,
        name: Optional[str] = None,
        add_to_project: bool = True,
        project_path: str = "",
    ) -> dict[str, Any]:
        """Create a new blank document of a given kind and save it to disk.

        Saved to `file_path` and, by default, added to the focused
        project, or to ``project_path`` when given. With several projects
        open, name the project: the focused one is whichever was clicked
        last, and a scratch sheet added to a production project stays in
        it. ``member_of`` reads back which projects now list the file.

        Args:
            kind: Document kind, 'PCB', 'SCH', 'PCBLIB', 'SCHLIB',
                'OUTPUTJOB', 'HarnessWiringDiagram' (a .WirDoc in a
                .PrjHar), or any other kind Altium's server module
                registers under.
            file_path: Absolute path where the new document should live.
                Use Windows backslashes.
            name: Optional display name. Defaults to the filename.
            add_to_project: Attach the new file to a project. Default
                True. Set False to leave it as a free document.
            project_path: The .PrjPcb to attach it to. An unknown path is
                refused before anything is created.

        The new document is focused, and ``focused`` says whether that
        took, since the next tool acts on the focused one. A save that
        fails is an error naming the cause.

        A path that is already OPEN is refused (``ALREADY_OPEN``): creating
        over an open document crashed Altium's PCB editor. Focus it with
        app_set_active_document instead. A file that exists on disk but is
        not open is replaced by the blank document.

        Returns:
            Dictionary with kind, file_path, saved, focused,
            added_to_project and member_of (project paths).
        """
        # A missing folder made Altium raise a modal save error that holds
        # the bridge until someone answers it; refused here first.
        folder = os.path.dirname(file_path)
        if os.path.isabs(file_path) and folder and not os.path.isdir(folder):
            return {"success": False, "error": "NOT_SAVED",
                    "reason": f"the folder does not exist: {folder}"}
        bridge = get_bridge()
        params: dict[str, Any] = {
            "kind": kind,
            "file_path": file_path,
            "add_to_project": "true" if add_to_project else "false",
        }
        if name:
            params["name"] = name
        if project_path:
            params["project_path"] = project_path
        result = await bridge.send_command_async(
            "application.create_document", params
        )
        return result

    @mcp.tool()
    async def app_document_owners() -> dict[str, Any]:
        """Which Claude session is editing which open document.

        Sessions share one Altium. A tool that writes claims the document
        it acts on; another session's write to it is refused
        (DOCUMENT_IN_USE) while the owner has written within the last
        ``idle_release_seconds``. Reads are never refused, and neither is
        the person at the dashboard.

        Returns:
            ``documents`` (each ``document``, ``session``, ``last_command``,
            ``seconds_since_write``, ``held``, ``yours``) and ``session``,
            this session's tag.
        """
        return await get_bridge().send_command_async("application.document_owners", {})

    @mcp.tool()
    async def app_claim_document(file_path: str) -> dict[str, Any]:
        """Take a document over from the session editing it.

        Only when the user says so: the other session's next write to it
        is then refused instead of this one's.

        Args:
            file_path: The document's full path.

        Returns:
            ``document``, ``session`` (this one) and ``previous_owner``.
        """
        return await get_bridge().send_command_async(
            "application.claim_document", {"file_path": file_path})

    @mcp.tool()
    async def app_release_document(file_path: str = "") -> dict[str, Any]:
        """Give up a document this session is editing.

        Another session can then write to it at once, instead of after
        ``idle_release_seconds``. Call it when done with a document that
        another session may want. A document another session holds is
        refused (NOT_YOURS); taking one over is app_claim_document.

        Args:
            file_path: The document's full path. Empty releases every
                document this session holds.

        Returns:
            ``released`` (the documents given up) and ``session``.
        """
        params = {"file_path": file_path} if file_path else {}
        return await get_bridge().send_command_async(
            "application.release_document", params)

    @mcp.tool()
    async def app_edited_documents(project_path: str = "", file_path: str = "",
                                   acknowledge_lost: bool = False) -> dict[str, Any]:
        """Which open documents hold edits that are not saved to disk.

        The bridge's own record, by full path: every command that edits
        marks the document it changed, and the entry goes when the file
        on disk gets newer (any save, Altium's own File > Save included)
        or the bridge closes it. Altium's ``modified`` flag cannot answer
        this: it misses edits made through the API, and on a PcbLib it
        reads false while the editor shows the library edited. The record
        is journaled in the workspace, so a script restart or a crash
        keeps it. Edits made by hand in Altium are not in it; app_list_documents
        gives both (``unsaved``).

        Args:
            project_path: Only documents of this project (full .PrjPcb
                path). Two projects may each hold a PCB.PcbDoc: each is
                its own entry.
            file_path: Only this document (full path).
            acknowledge_lost: Clear the ``lost`` list (of file_path, or
                all of it) instead of reading.

        Returns:
            ``documents`` (each ``file_path``, ``projects``, ``last_edit``,
            ``last_command``, ``session``, ``file_age_then`` /
            ``file_age_now``, ``open``, ``note``), ``lost`` (documents
            edited and gone unsaved: closed without saving, or not open
            when the bridge started again), ``journal``. With
            acknowledge_lost, ``acknowledged``.
        """
        params = {k: v for k, v in (("project_path", project_path),
                                    ("file_path", file_path)) if v}
        if acknowledge_lost:
            params.pop("project_path", None)
            return await get_bridge().send_command_async(
                "application.acknowledge_lost", params)
        return await get_bridge().send_command_async(
            "application.get_edited_documents", params)

    @mcp.tool()
    async def app_list_documents() -> list[dict[str, Any]]:
        """List all documents known to the current Altium workspace.

        Returns both project members and any free documents. Each entry
        carries a `loaded` flag that distinguishes "listed as project
        member on disk" from "actually resident in the editor".
        Project-scope queries (query_objects, batch_modify, ...) only
        iterate loaded sheets, if `loaded` is false for sheets you need
        to hit, call load_project_sheets first.

        Returns:
            List of document information dictionaries containing:
            - file_name: Document file name
            - file_path: Full file path
            - document_kind: Type of document (SCH, PCB, etc.)
            - loaded: True if the doc is resident in the editor server.
              False means it's a project member on disk whose editor
              state hasn't been opened yet.
            - modified: Altium's own flag. A false is a floor rather than
              a clean bill: it misses edits made through the API, and on
              a PcbLib it reads false while the editor shows it edited.
            - edited: True if a command edited it and the file on disk
              has not been saved since (the bridge's own record,
              app_edited_documents); last_edit and last_command with it.
            - unsaved: modified or edited. The one to ask before reading
              a document's file from disk.
        """
        bridge = get_bridge()
        result = await bridge.send_command_async("application.get_open_documents")
        return result

    @mcp.tool()
    async def app_diag_workspace(pattern: str = "request_*.json") -> dict[str, Any]:
        """Diagnostic: enumerate workspace files via Altium's FindFiles helper.

        Reports workspace_dir, the pattern used, match_count and the first
        10 matching filenames. Used to validate the per-request file
        enumeration that the dispatcher relies on.
        """
        bridge = get_bridge()
        return await bridge.send_command_async(
            "application.diag_workspace",
            {"pattern": pattern},
            timeout=10.0,
        )

    @mcp.tool()
    async def app_get_active_document(session: bool = False) -> dict[str, Any]:
        """Get information about the currently active (focused) document.

        Several Claude sessions can share one Altium. Each command runs on
        its own session's document (the last one it focused), which Altium
        puts back in front first if anything else moved the focus. So by
        default this answers what is REALLY in front, which may be another
        session's document or one a person has just opened. To work on that
        document, focus it (app_set_active_document); it then becomes this
        session's.

        Args:
            session: True for this session's own document instead, brought
                back to the front first if something else is there.

        Returns:
            Dictionary with active document information:
            - file_name: Document file name
            - file_path: Full file path
            - document_kind: Type of document (SchDoc, PcbDoc, etc.)
            - modified: True if the editor holds unsaved edits. A false
              is a floor rather than a clean bill, since the flag does
              not always propagate from ProcessControl.
            Returns empty dict if no document is active.
        """
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "application.get_active_document",
            {} if session else {"front": "true"})
        return result

    @mcp.tool()
    async def app_set_active_document(file_path: str,
                                      project_path: str = "") -> dict[str, Any]:
        """Bring a document to the front by its full path, and check it is.

        A bare file name is taken when exactly one open document carries
        it; two open files of that name, or a relative path, are refused
        (it could name the same-named file of another project). With
        project_path the project is opened if needed, the document must be
        one of its documents, and it is opened inside it when not loaded.
        The front is read back; anything else in front is refused.

        Args:
            file_path: Absolute path of the document, or its file name
                when only one open document has it.
            project_path: Absolute path of its project (.PrjPcb); needed to
                open a document that is not loaded.

        Returns:
            ``file_path``, ``project_path``, ``opened`` (the document was
            opened first), ``project_opened``.
        """
        from ..bridge.exceptions import AltiumError

        bridge = get_bridge()
        params = {"file_path": file_path}
        if project_path:
            params["project_path"] = project_path
        opened = False
        try:
            result = await bridge.send_command_async(
                "application.set_active_document", params)
        except AltiumError as exc:
            # Without a project the bridge opens nothing: a file that is
            # not loaded is opened here the old way, then fronted.
            if (project_path or "not loaded" not in str(exc).lower()
                    or not os.path.isfile(file_path)):
                raise
            # file_path names the document the open acts on, so ownership
            # judges that one and not whichever document is in front.
            await bridge.send_command_async("application.run_process", {
                "process_name": "WorkspaceManager:OpenObject",
                "parameters": f"ObjectKind=Document|FileName={file_path}",
                "file_path": file_path})
            opened = True
            result = await bridge.send_command_async(
                "application.set_active_document", params)
        if opened:
            result = {"opened": True, **(result if isinstance(result, dict) else {})}
        if isinstance(result, dict):
            return {"success": True, "file_path": file_path, **result}
        return {"success": True, "file_path": file_path}

    @mcp.tool()
    async def app_set_active_project(project_path: str) -> dict[str, Any]:
        """Open a project by its full path (if needed) and list its documents.

        Open the project before naming any of its documents: a document
        opened while its project is closed belongs to no project.

        Args:
            project_path: Absolute path of the .PrjPcb.

        Returns:
            ``project_path``, ``opened`` (it was not open before), and
            ``files``: every document with ``file_path``, ``kind``,
            ``in_project_folder``, ``exists``, ``loaded``, ``front``,
            ``modified``, ``edited``, ``unsaved``.
        """
        bridge = get_bridge()
        return await bridge.send_command_async(
            "application.set_active_project", {"project_path": project_path})

    @mcp.tool()
    async def app_get_project_files(project_path: str) -> dict[str, Any]:
        """Every document of an open project by full path, and its state.

        Shared files outside the project folder are listed too. Use it to
        find a document's full path before naming it.

        Args:
            project_path: Absolute path of an open .PrjPcb.

        Returns:
            ``project_path`` and ``files`` as app_set_active_project.
        """
        bridge = get_bridge()
        return await bridge.send_command_async(
            "application.get_project_files", {"project_path": project_path})

    @mcp.tool()
    async def app_get_version() -> dict[str, Any]:
        """Get the version of Altium Designer.

        Uses Client.GetProductVersion internally. If that API is unavailable
        (older builds or restricted script context), the returned dictionary
        will omit "version" and include a "note" field instead.

        Returns:
            Dictionary with product_name and either:
            - version: Full version string (when Client.GetProductVersion works)
            - note: Explanation when the version API is unavailable
        """
        bridge = get_bridge()
        result = await bridge.send_command_async("application.get_version")
        return result

    # ------------------------------------------------------------------
    # Preferences, menu execution, clipboard
    # ------------------------------------------------------------------

    @mcp.tool()
    async def app_get_preferences() -> dict[str, Any]:
        """Get key Altium Designer preferences.

        Returns PCB preferences (snap grid, display unit) from the active board
        and schematic preferences (visible/snap grid) from the active schematic.
        Values are null if no PCB or schematic is currently open.

        Returns:
            Dictionary with "pcb" and "schematic" sub-objects containing
            grid and unit settings
        """
        bridge = get_bridge()
        result = await bridge.send_command_async("application.get_preferences")
        return result

    @mcp.tool()
    async def app_autosave(
        enabled: Optional[bool] = None,
        interval_minutes: Optional[int] = None,
    ) -> dict[str, Any]:
        """Read, or set, Altium's auto-save: whether it saves backup
        copies of open documents, and how often.

        Call with nothing to read. Both values are read back.

        Args:
            enabled: Auto-save on (True) or off (False).
            interval_minutes: Minutes between saves, 1 or more.

        Returns:
            ``enabled``, ``interval_minutes`` and ``changed``.
        """
        params: dict[str, Any] = {}
        if enabled is not None:
            params["enabled"] = "true" if enabled else "false"
        if interval_minutes is not None:
            if interval_minutes < 1:
                return {"ok": False, "reason": "interval_minutes is 1 or more"}
            params["interval"] = str(interval_minutes)
        return await get_bridge().send_command_async("application.autosave", params)

    @mcp.tool()
    async def app_format_value(
        action: str,
        text: Optional[str] = None,
        value: Optional[Any] = None,
        kind: Optional[str] = None,
        decimal: Optional[str] = None,
    ) -> dict[str, Any]:
        """Read, write or clean up a component value. How it is written is
        the user's choice on the Config tab of the bridge panel in Altium,
        read on every call: RKM (IEC 60062, a letter where the decimal
        point would be: 4K7, 0R005, 2u2, 10uF, 3V3), SI (4.7k, 0.005, 2.2u,
        3.3V), SI with the unit (2.2uF, 100nF, 10uH; never on resistors), or
        None, which leaves values as written: cleanup returns the text
        unchanged and tostring is refused. The reply's ``value_format``
        says which applied. Do not pick a form for the user.

        Done by the bridge's own value engine (no document is read or
        touched), so a script can use the same rules. NO ROUNDING: a value
        is digits and a power of ten, exact to the last digit.

        Reading is tolerant: 4.7k, 4,7 kOhm, 10 000uF, 2.2uF, 0.1 uF,
        3,3 V, 125 degC. The unit letter decides the kind; without one,
        p / n / u is a capacitor and G / M / m / K a resistor. Letters
        that could read two ways are blocked: on a resistor m is MEGA
        (milli and micro are written 0R005, 0R0005); on volts and amperes
        M is milli; femto is never read (100 fF is 0p1). The value ends at
        the first space or character that is not part of it ("10uF 50V"
        and "10uF/50V" read 10uF, the rest comes back in ``rest``); a value
        that runs on into digits or letters it cannot use ("10.1.1k") is
        refused.

        Args:
            action: ``cleanup`` (text -> the proper text), ``fromstring``
                (text -> value and kind) or ``tostring`` (kind + value ->
                text).
            text: The value as written, for cleanup / fromstring.
            value: The value in the base unit (ohm, farad, henry, volt,
                ampere, %, ppm, degree C) for tostring: a string such as
                "0.0000022" or "1e3", or a number.
            kind: ohm, farad, henry, volt, ampere, percent, ppm or
                celsius (also R, C, L, V, A). Takes precedence over the
                text; a unit in the text that disagrees is a note.
            decimal: The decimal separator of the SOURCE text, "." or
                ",", for "1,000" / "1.000"; default this machine's.

        Returns:
            ``text`` (cleanup, tostring), ``value`` as an exact decimal
            string and ``kind`` (cleanup, fromstring), ``rest`` (what
            followed the value), ``notes`` (every guess made) and
            ``value_format`` (cleanup, tostring).
        """
        act = (action or "").strip().lower()
        if act not in ("cleanup", "fromstring", "tostring"):
            return {"ok": False,
                    "reason": "action is cleanup, fromstring or tostring"}
        if decimal not in (None, "", ".", ","):
            return {"ok": False, "reason": "decimal is '.' or ','"}
        params: dict[str, Any] = {"action": act}
        if act == "tostring":
            if value is None or not kind:
                return {"ok": False, "reason": "tostring needs kind and value"}
            if isinstance(value, bool):
                return {"ok": False, "reason": "value is a number"}
            params["value"] = repr(value) if isinstance(value, float) else str(value)
        else:
            if text is None or not str(text).strip():
                return {"ok": False, "reason": f"{act} needs text"}
            params["text"] = fold_value_text(str(text))
        if kind:
            params["kind"] = kind
        if decimal:
            params["decimal"] = decimal
        if act == "fromstring":
            return await get_bridge().send_command_async("application.format_value", params)

        from ..preferences import value_format, value_unit
        style, unit = value_format(), value_unit()
        if style == "none" and act == "tostring":
            return {"ok": False, "value_format": "none",
                    "reason": "No value format is chosen: the Config tab of the "
                              "bridge panel in Altium says None, so values are "
                              "left as written. The user can choose one there."}
        reply = await get_bridge().send_command_async("application.format_value", params)
        if not isinstance(reply, dict) or reply.get("success") is False or "text" not in reply:
            return reply
        reply = dict(reply)
        if style == "none":
            reply["text"] = str(text)
            reply["note"] = ("Left as written: the value format on the Config tab "
                             "of the bridge panel is None.")
        elif style == "si":
            exact = params.get("value") if act == "tostring" else reply.get("value")
            kind_of = kind if act == "tostring" else reply.get("kind")
            si = si_value_text(exact, kind_of or "", unit == "with")
            if si is None:
                return {"ok": False, "value_format": "si",
                        "reason": f"No SI form for kind {kind_of!r}; the value read "
                                  f"{exact!r}."}
            reply["text"] = si
        reply["value_format"] = style + ("_unit" if style == "si" and unit == "with" else "")
        return reply

    def _expected_dialog(exc: Exception, wanted: str) -> str:
        """The title of the open dialog a timeout names that contains
        ``wanted``; '' when none does or nothing was wanted."""
        wanted = (wanted or "").strip().lower()
        if not wanted:
            return ""
        details = getattr(exc, "details", None) or {}
        if details.get("dialog_for_request") is False:
            return ""
        probe = details.get("dialogs") or {}
        if probe.get("blocked") is False:
            return ""
        for d in probe.get("dialogs") or []:
            title = str((d or {}).get("title") or "")
            if wanted in title.lower():
                return title
        return ""

    @mcp.tool()
    async def app_run_menu(menu_path: str, expect_dialog: str = "") -> dict[str, Any]:
        """Dispatch a menu command by path using the focused editor.

        Dispatch is not execution: Altium accepts an unknown or
        unavailable process in silence, so the reply says ``dispatched``
        with ``outcome_verified: false``. Use app_click_menu when the
        command must actually run; it clicks the real menu and fails on a
        path that does not exist.

        Resolves built-in paths and Altium's installed menu definitions,
        including translated captions. Use app_find_menu_command to search.
        UNMAPPED_MENU_PATH includes nearby matches. Use app_click_menu for
        a custom menu path visible in Altium.

        For Project|Component Links, focus the intended PCB first. Its
        Edit Component Links dialog is recognized automatically. Supply
        ``expect_dialog`` to match a specific title for any menu command.
        A match verifies only that the requested dialog opened. Inspect
        it with ``app_list_open_dialogs`` before applying an update.

        Args:
            menu_path: Menu path using pipe separators (e.g., "File|Save All")
            expect_dialog: Part of the title of the dialog the command
                opens.

        Returns:
            Dictionary with dispatched, outcome_verified, menu_path, and
            the process used. Verify the effect before repeating a command.
        """
        bridge = get_bridge()
        expect_dialog = (expect_dialog or "").strip()
        try:
            try:
                result = await bridge.send_command_async(
                    "application.execute_menu",
                    {"menu_path": menu_path, "unmapped_ok": True}
                )
            except AltiumCommandError as exc:
                if getattr(exc, "code", "") != "UNMAPPED_MENU_PATH":
                    raise
                result = {"mapped": False}
            if isinstance(result, dict) and result.get("mapped") is False:
                return await _run_declared_menu(bridge, menu_path, expect_dialog)
        except AltiumTimeoutError as exc:
            opened = _expected_dialog(exc, expect_dialog)
            if not opened:
                raise
            return {"success": True, "dispatched": True, "menu_path": menu_path,
                    "awaiting_dialog": True, "dialog": opened,
                    "status": "awaiting_dialog", "dialog_title": opened,
                    "next_tool": "app_list_open_dialogs",
                    "outcome_verified": True,
                    "next_step": ("the dialog is open and holds Altium: read it with "
                                  "app_list_open_dialogs, then set and press what "
                                  "the task needs")}
        # Report what the handler said, and nothing it did not say. The
        # previous ``{"success": True, **result}`` did preserve an
        # explicit ``success: false`` (the spread wins), but it INVENTED
        # a success for any reply that carried no verdict at all, and
        # ``result or {"success": True, ...}`` turned an empty reply
        # into a success outright. Both manufactured the one fact this
        # tool has no way to establish.
        if isinstance(result, dict):
            return result
        return {
            "success": False,
            "dispatched": False,
            "menu_path": menu_path,
            "reason": "the bridge returned no usable reply for "
                      f"{menu_path!r}, so nothing is known about it",
        }

    @mcp.tool()
    async def app_set_intent(intent: str) -> dict[str, Any]:
        """Tell the dashboard what high-level task the agent is working on.

        The text is written to ``workspace/intent.txt`` where the web
        dashboard polls it and shows a banner. Purely informational --
        does not affect tool dispatch in any way. Call this once at the
        start of a long task ("reviewing buck-converter feedback divider",
        "auto-placing the analog front-end on sheet B") so the user
        watching the dashboard knows what's happening between IPC
        events. Pass an empty string to clear the banner.

        Args:
            intent: Short human-readable description (one line, <=240 chars).

        Returns:
            ``{"ok": true, "intent": "<truncated text>"}``.
        """
        from ..config import get_config
        text = (intent or "").strip()
        if len(text) > 240:
            text = text[:240]
        path = get_config().workspace_dir / "intent.txt"
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            if text:
                # Atomic write (temp + os.replace) so the Altium polling
                # loop only ever opens a complete, CLOSED file. A plain
                # write_text holds intent.txt open for write; if the loop
                # reads it in that window it hits a sharing violation that
                # the script engine surfaces as a modal. Invariant: every
                # workspace file the Pascal side reads MUST be written this
                # way (see request files, dashboard.heartbeat).
                tmp = path.with_suffix(".txt.tmp")
                tmp.write_text(text, encoding="utf-8")
                replace_with_retry(tmp, path)
            elif path.exists():
                path.unlink()
        except OSError as e:
            return {"ok": False, "error": str(e)}
        return {"ok": True, "intent": text}

    @mcp.tool()
    async def app_get_clipboard() -> dict[str, Any]:
        """Get text content from the Windows clipboard.

        Returns whatever text is currently on the clipboard, which can be
        useful for reading data copied from Altium dialogs or reports.

        Returns:
            Dictionary with "text" containing the clipboard content.
            Returns empty string if clipboard is empty or non-text.
        """
        bridge = get_bridge()
        result = await bridge.send_command_async("application.get_clipboard_text")
        return result
