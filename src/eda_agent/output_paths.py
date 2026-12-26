# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""What a tool may write to a path its caller names.

Text in a design file can steer the model that reads it (SECURITY.md), so a
path a tool is handed is not proof of what the user wants. An export writes
its own kind of file and no other: a deck is never a .cmd, a netlist never
replaces a script. Any folder is allowed, since exports belong beside the
project they came from.

``RULES`` names every argument that says where a tool writes. It is checked
in front of the tool (``with_output_check``), for single calls, ``items``,
family members and the minimal toolset alike. A tool with such an argument
and no entry here or in ``NOT_WRITTEN`` fails tests/test_output_paths.py.
"""
from __future__ import annotations

import functools
import inspect
import os
import re
from pathlib import Path
from typing import Any, Callable, Optional, Union

#: The argument is a folder; the tool names the files in it itself.
FOLDER = "folder"
#: The tool replaces the extension with its own.
OWN_SUFFIX = "own suffix"
#: Many kinds are legitimate: anything but a file that something runs.
NOT_A_PROGRAM = "not a program"

#: Files Windows, macOS, a shell, Python or Office runs or loads.
PROGRAM_TYPES = frozenset("""
    .app .application .appref-ms .bash .bat .chm .cmd .com .command .cpl .desktop
    .dll .dylib .exe .fish .gadget .hta .inf .ins .jar .js .jse .ksh .lnk .lua
    .mjs .msc .msi .msp .mst .ocx .pif .pl .plist .ps1 .ps1xml .psd1 .psm1 .pth
    .py .pyc .pyd .pyw .pyz .rb .reg .scf .scr .service .sh .so .sys .url .vb
    .vbe .vbs .ws .wsc .wsf .wsh .xla .xlam .xll .zsh
""".split())

Rule = Union[str, frozenset]


def _types(text: str) -> frozenset:
    return frozenset(text.split())


_SVG = _types(".svg")
_PNG = _types(".png")
_CSV = _types(".csv .txt")
_HTML = _types(".html .htm")
_STEP = _types(".step .stp")
_KICAD_BOARD = _types(".kicad_pcb")
#: What EasyEDA's exports come as; its reply gives a missing extension.
_EASYEDA = _types("""
    .asc .cir .csv .d356 .dsn .dxf .enet .epro .epro2 .eprj .glb .gz .html .ipc
    .jpeg .jpg .json .net .obj .pcbdoc .pdf .png .rte .schdoc .ses .sp .step .stp
    .svg .tel .txt .wrl .xls .xlsx .xml .zip
""")

RULES: dict[str, dict[str, Rule]] = {
    # SPICE, netlists, tables and reports
    "design_export_spice_deck": {"path": _types(".cir .ckt .net .sp .spice")},
    "sim_run_deck": {"file_path": _types(".nsx")},
    "design_session_report": {"output_path": _types(".md .markdown .txt")},
    "proj_export_netlist": {"output_path": _types(".asc .csv .net .txt")},
    "proj_export_variant_matrix_csv": {"output_path": _CSV},
    "pcb_export_stackup_csv": {"output_path": _CSV},
    "kicad_export_stackup_csv": {"output_path": _CSV},
    "lib_get_pin_list": {"output_path": _types(".json .txt")},
    "pcb_save_board_text": {"path": _types(".asc .ascii .json .txt")},
    "proj_export_bom_html": {"output_path": _HTML},
    "easyeda_export_bom_html": {"output_path": _HTML},
    "lib_library_report": {"out_path": _HTML},
    # Pictures
    "sch_render_svg": {"output_path": _SVG},
    "pcb_render_svg": {"output_path": _SVG},
    "lib_render_symbol": {"path": OWN_SUFFIX},
    "lib_render_footprint": {"path": OWN_SUFFIX},
    "footprint_render_package": {"path": OWN_SUFFIX},
    "design_visual_review": {"output_path": OWN_SUFFIX},
    "pcb_render_png": {"path": _PNG},
    "pcb_render_3d": {"output_path": _types(".bmp .jpeg .jpg .png .tif .tiff .webp"),
                      "scene_out": _types(".npz")},
    "pcb_plan_placement": {"render_png": _PNG},
    "footprint_check_3d_model": {"png_path": _PNG},
    "sch_preview_template": {"png_path": _PNG},
    "sch_draw_template": {"png_path": _PNG},
    "app_screenshot": {"path": _PNG},
    "proj_export_image": {"output_path": _types(".bmp .jpeg .jpg .pdf .png")},
    "proj_export_pdf": {"output_path": _types(".pdf")},
    # 3D models
    "proj_export_step": {"output_path": _STEP},
    "proj_export_multiboard_step": {
        "output_path": _types(".step .stp .x_b .x_t .xmt_bin .xmt_txt .xt")},
    "lib_export_3d_model": {"out_path": _STEP},
    "pcb_export_component_3d": {"out_path": _STEP},
    "pcb_export_component_model": {"out_path": _STEP},
    # Altium documents and libraries
    "app_create_document": {"file_path": NOT_A_PROGRAM},
    "proj_create": {"project_path": NOT_A_PROGRAM},
    "sch_save_copy_as": {"target_path": _types(".schdoc")},
    "pcb_save_copy_as": {"target_path": _types(".pcbdoc")},
    "lib_save_footprint_library": {"out_path": _types(".pcblib")},
    "pcb_make_library": {"out_path": _types(".pcblib")},
    "pcb_make_pad_via_library": {"out_path": _types(".pvlib")},
    "proj_make_schematic_library": {"out_path": _types(".schlib")},
    "lib_build_integrated_library": {"package_path": _types(".libpkg")},
    # KiCad documents and libraries
    "lib_export_kicad_symbol": {"output_path": _types(".kicad_sym")},
    "lib_export_kicad_footprint": {"output_path": _types(".kicad_mod")},
    "kicad_generate_schematic": {"output_path": _types(".kicad_sch")},
    "kicad_generate_pcb": {"output_path": _KICAD_BOARD},
    "kicad_get_board_text": {"output_path": _types(".kicad_pcb .txt")},
    "kicad_save_board_copy": {"path": _KICAD_BOARD},
    "kicad_run_jobset": {"output": NOT_A_PROGRAM},
    # Folders
    "part_fetch": {"download_dir": FOLDER},
    "lib_create_3d_model": {"output_dir": FOLDER},
    "lib_easyeda_import": {"output_dir": FOLDER},
    "lib_extract_cse_zip": {"dest_dir": FOLDER},
    "lib_extract_embedded_models": {"out_dir": FOLDER},
    "lib_generate_ipc_batch": {"output_dir": FOLDER},
    "proj_convert_to_kicad": {"output_dir": FOLDER},
    "proj_import_from_kicad": {"output_dir": FOLDER},
    "proj_create_outjob": {"output_dir": FOLDER},
    "proj_export_jlc_assembly": {"output_dir": FOLDER},
    "proj_prepare_assembly_cpl": {"output_dir": FOLDER},
    "proj_print_all_variants": {"output_dir": FOLDER},
    "easyeda_generate_fab_package": {"output_dir": FOLDER},
    **{f"kicad_{name}": {"output_dir": FOLDER} for name in """
        export_3dpdf export_bom export_drill export_dxf export_footprint_svg
        export_gerbers export_glb export_ipc2581 export_ipcd356 export_netlist
        export_odb export_pcb export_pdf export_pos export_sch
        export_schematic_pdf export_schematic_svg export_spice export_step
        export_stl export_symbol_svg export_vrml generate_fab_package
        generate_project render_3d upgrade_footprint_library
        upgrade_symbol_library""".split()},
    **{f"easyeda_{name}": {"save_to": _EASYEDA} for name in """
        export_3d export_altium export_bom export_dsn export_dxf
        export_flying_probe export_gerber export_ipc2581 export_ipcd356
        export_netlist export_pads export_pcb_info export_pdf
        export_pick_and_place export_schematic_bom export_schematic_document
        export_schematic_netlist export_simulation_netlist export_test_points
        render_image""".split()},
}

#: Arguments that look like the above and name no file the tool writes:
#: one that is read or recorded, or where an output was wanted by a tool
#: that says how to get it and writes nothing.
NOT_WRITTEN = frozenset({
    ("datasheet_find_pages", "path"), ("datasheet_view_page", "path"),
    ("design_read_rules_export", "path"), ("design_session_log", "path"),
    ("easyeda_import_routing", "path"), ("footprint_compare_pinout", "path"),
    ("kicad_lib_set_table", "path"), ("proj_export_dxf", "output_path"),
    ("proj_run_output", "output_path"), ("proj_project_setup", "output_path"),
})


def is_program(path: str) -> bool:
    """Whether a file of this name is run or loaded by something: a script,
    an executable, a shortcut, or a dot file such as .bashrc."""
    name = re.split(r"[\\/]", str(path or ""))[-1].strip().rstrip(". ").lower()
    return name.startswith(".") or os.path.splitext(name)[1] in PROGRAM_TYPES


def _outside_workspace(path: str) -> bool:
    from .config import get_config
    try:
        root = Path(get_config().workspace_dir).resolve()
        return not Path(path).expanduser().resolve().is_relative_to(root)
    except (OSError, ValueError, RuntimeError):
        return True


def refuse_output(path: Any, rule: Rule) -> Optional[str]:
    """Why a tool with this rule must not write here, or None if it may."""
    given = str(path or "")
    if not given.strip():
        return None                      # the tool's own default place
    if any(ord(c) < 32 for c in given):
        return "it holds a control character"
    # "startup.cmd:x.cir" is a stream of startup.cmd, not a .cir file.
    if os.name == "nt" and ":" in re.sub(r"^(\\\\[?.]\\)?[A-Za-z]:", "", given):
        return "a colon belongs only after the drive letter"
    suffix = os.path.splitext(re.split(r"[\\/]", given)[-1])[1].lower()
    if rule == NOT_A_PROGRAM:
        if is_program(given):
            return "that is a script, program or settings file, which this tool does not write"
    elif isinstance(rule, frozenset):
        bare = rule is _EASYEDA and not suffix and not is_program(given)
        if suffix not in rule and not bare:
            return (f"this tool writes {', '.join(sorted(rule))}, "
                    f"not {suffix or 'a file without an extension'}")
    from .safety import readonly_mode
    if readonly_mode() and _outside_workspace(given):
        return ("edits are set to read-only, so files are written only inside "
                "the workspace folder; leave the path out to write there")
    return None


def cli_output_refusal(args: list) -> Optional[str]:
    """Why a kicad-cli call must not run for the output it names, or None."""
    words = [str(a) for a in args]
    for i, word in enumerate(words):
        if word in ("-o", "--output"):
            path = words[i + 1] if i + 1 < len(words) else ""
        elif word.startswith("--output="):
            path = word.partition("=")[2]
        elif word.startswith("-o") and not word.startswith("--"):
            path = word[2:].lstrip("=")
        else:
            continue
        why = refuse_output(path, NOT_A_PROGRAM)
        if why is not None:
            return f"output '{path}' is refused: {why}. Nothing was written."
    return None


def with_output_check(fn: Callable, name: str) -> Callable:
    """``fn``, refusing a call whose output path breaks the tool's rule."""
    rules = RULES.get(name)
    if not rules or not inspect.iscoroutinefunction(fn) \
            or getattr(fn, "checks_output", False):
        return fn
    from .tools.bulk import _resolved_signature
    signature = _resolved_signature(fn)

    @functools.wraps(fn)
    async def checked(*args: Any, **kwargs: Any) -> Any:
        given = signature.bind_partial(*args, **kwargs).arguments
        for argument, rule in rules.items():
            why = refuse_output(given.get(argument), rule)
            if why is not None:
                text = f"{argument} '{given[argument]}' is refused: {why}. Nothing was written."
                return {"ok": False, "success": False, "code": "OUTPUT_PATH_REFUSED",
                        "error": text, "reason": text}
        return await fn(*args, **kwargs)

    checked.__signature__ = signature
    checked.checks_output = True
    return checked
