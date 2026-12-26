# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Datasheet-discipline guidance injected into component-touching responses.

The agent's job in any design task is to ground conclusions in the
actual manufacturer datasheet, not in library metadata. This module
is the single source of truth for that rule.

Every tool that surfaces component information (BOM, component list,
design diff, library search result, simulation readiness, design
review) calls ``tag_response(response, parts)`` before returning.
The caller gets two extra fields:

  - ``_datasheet_guidance`` , rules + action_required text + structured
                               per-part search hints
  - ``_datasheet_parts``    , the unique (manufacturer, part_number,
                               designators) list the LLM should fetch
                               datasheets for

The full rules go out with the first tagged reply of a server and with
every ``REMIND_EVERY``-th after it; the replies between carry the one-line
rule and the search queries.

The rules make it explicit that when a datasheet isn't already on
hand, the LLM MUST use ``WebSearch`` / ``WebFetch`` to locate and
download the PDF from the manufacturer before drawing conclusions.
"""

from __future__ import annotations

from typing import Any


DATASHEET_RULES: list[str] = [
    "Read the manufacturer datasheet before stating a device fact: pin "
    "function or number, voltage rating, current limit, package, "
    "polarity, default state, registers, thresholds, timing, thermal "
    "and ESD or clamp data, "
    "internal blocks, recommended layout, decoupling, pull values or "
    "the footprint pad map. These are where a plausible guess is most "
    "often wrong.",
    "Symbol metadata (Description, Comment, Value, Manufacturer, "
    "Manufacturer Part Number), footprint pad mapping, distributor "
    "pages, parametric search results and what you remember of a part "
    "from earlier turns are hints for finding the datasheet, not "
    "substitutes for it: libraries and memory are both wrong often "
    "enough to matter.",
    "When the datasheet is not in the conversation yet, find it first "
    "(WebSearch '<manufacturer> <part_number> datasheet filetype:pdf', "
    "a manufacturer or major-distributor link, WebFetch the PDF), then "
    "answer.",
    "Cite the section or page for each fact taken from a datasheet. "
    "Without a citation the fact is unverified; say so, or fetch it.",
    "Vendors of nominally identical generic parts (2N3904, 1N4148, "
    "common op-amps, LDOs) differ in absolute maximum ratings and "
    "sometimes in pinout, so name the vendor whose datasheet you used.",
    "Check again for parts looked at earlier in the session: a near "
    "part number (LM317 vs LM317T vs LM317M) is easy to confuse from "
    "memory and the datasheet tells them apart.",
    "If a datasheet cannot be found after a real search (proprietary, "
    "obsolete, NDA-only), tell the user and do not guess: a plausible "
    "wrong answer costs more than 'I don't know'.",
    "This holds for quick questions too: a fast wrong answer about a "
    "real device is still wrong.",
]


def _normalize(value: Any) -> str:
    return str(value or "").strip()


def extract_unique_parts(
    components: Any = None,
    bom: Any = None,
) -> list[dict[str, str]]:
    """Pull unique (manufacturer, part_number, designators) triples from
    either a components-list response or a BOM-shaped response.

    BOM data takes priority (it carries manufacturer part numbers).
    Falls back to the component-list's Comment/Value field when no BOM
    is present. Dedup is case-insensitive on (manufacturer, part_number).
    """
    seen: set[tuple[str, str]] = set()
    out: list[dict[str, str]] = []

    def _push(mfr: str, part: str, desig: str) -> None:
        if not part:
            return
        key = (mfr.lower(), part.lower())
        if key in seen:
            return
        seen.add(key)
        out.append({
            "manufacturer": mfr,
            "part_number": part,
            "designators": desig,
        })

    if isinstance(bom, dict):
        rows = bom.get("bom") or bom.get("items") or bom.get("rows") or []
        if isinstance(rows, list):
            for row in rows:
                if not isinstance(row, dict):
                    continue
                mfr = _normalize(
                    row.get("Manufacturer") or row.get("manufacturer")
                )
                part = _normalize(
                    row.get("ManufacturerPartNumber")
                    or row.get("manufacturer_part_number")
                    or row.get("PartNumber")
                    or row.get("part_number")
                    or row.get("Comment")
                    or row.get("comment")
                )
                desig = _normalize(
                    row.get("Designator")
                    or row.get("designator")
                    or row.get("Designators")
                )
                _push(mfr, part, desig)

    # Components are a fallback source, BOM manufacturer part numbers
    # are authoritative when present. Only walk the component list when
    # BOM produced nothing, to avoid merging the same parts under
    # inconsistent names (e.g. "STM32F411RE" in the BOM vs a shortened
    # "STM32F411" in the symbol Comment field).
    if not out and isinstance(components, dict):
        rows = components.get("components") or components.get("items") or []
        if isinstance(rows, list):
            for row in rows:
                if not isinstance(row, dict):
                    continue
                mfr = _normalize(
                    row.get("Manufacturer")
                    or row.get("manufacturer")
                    or row.get("ManufacturerName")
                )
                part = _normalize(
                    row.get("ManufacturerPartNumber")
                    or row.get("manufacturer_part_number")
                    or row.get("PartNumber")
                    or row.get("part_number")
                    or row.get("Comment")
                    or row.get("comment")
                    or row.get("value")
                )
                desig = _normalize(
                    row.get("designator")
                    or row.get("Designator")
                )
                _push(mfr, part, desig)

    return out


def _search_hint(part: dict[str, str]) -> dict[str, str]:
    mfr = part.get("manufacturer", "")
    pn = part.get("part_number", "")
    query_part = f"{mfr} {pn}".strip() if mfr else pn
    return {
        "manufacturer": mfr,
        "part_number": pn,
        "designators": part.get("designators", ""),
        "datasheet_query": f"{query_part} datasheet filetype:pdf",
        "vendor_product_query": f"{query_part} site:{mfr.lower()}.com" if mfr else "",
    }


REMIND_EVERY = 10
_tagged = 0


def _full_rules_due() -> bool:
    global _tagged
    _tagged += 1
    return (_tagged - 1) % REMIND_EVERY == 0


def _short_block(parts: list[dict[str, str]], context: str) -> dict[str, Any]:
    """The reminder between two full ones."""
    return {
        "__DATASHEET_FIRST__": (
            "Device claims rest on the manufacturer datasheet, fetched and "
            "cited; these fields are hints. Rules: "
            "design_datasheet_checklist."),
        "unique_part_count": len(parts),
        "search_hints": [_search_hint(p) for p in parts],
        "context": context,
    }


def build_guidance_block(
    parts: list[dict[str, str]] | None = None,
    context: str = "",
) -> dict[str, Any]:
    """Build the ``_datasheet_guidance`` dict that gets attached to
    a component-returning response, with the rules in full.

    ``context`` is an optional short string describing where this was
    tagged from (e.g. "bom", "components", "design_diff"). It lands
    in the guidance so the LLM can see which flow triggered the
    reminder, but it's purely informational.
    """
    parts = parts or []
    return {
        "__DATASHEET_FIRST__": (
            "Device claims rest on the manufacturer datasheet, fetched "
            "and cited before the answer, not on library metadata or "
            "memory."
        ),
        "datasheet_rules": DATASHEET_RULES,
        "action_required": (
            "For each part in _datasheet_parts whose datasheet is not "
            "in this conversation: WebSearch its datasheet_query, "
            "WebFetch the manufacturer PDF, and ground each claim about "
            "the part in it with a section or page citation. If it "
            "cannot be found after a real search, say so rather than "
            "guess."
        ),
        "unique_part_count": len(parts),
        "search_hints": [_search_hint(p) for p in parts],
        "reminder": (
            "Symbol Comment, Description and Value, footprint "
            "assignments, distributor copy and earlier-turn memory are "
            "hints; the manufacturer datasheet is the source. Cite the "
            "section or page when you state a fact."
        ),
        "context": context,
    }


def tag_response(
    response: Any,
    *,
    components: Any = None,
    bom: Any = None,
    explicit_parts: list[dict[str, str]] | None = None,
    context: str = "",
) -> Any:
    """Attach ``_datasheet_guidance`` + ``_datasheet_parts`` to a response.

    Call signatures:
      - Most call-sites pass ``components=response`` or ``bom=response``
        and let the helper extract parts.
      - For responses that already carry a curated part list (e.g.,
        readiness), pass ``explicit_parts`` directly.

    No-ops gracefully if ``response`` isn't a dict, the caller's
    result is returned unchanged so this is safe to wrap every
    send_command_async return.
    """
    if not isinstance(response, dict):
        return response
    if explicit_parts is not None:
        parts = explicit_parts
    else:
        parts = extract_unique_parts(components=components, bom=bom)
    response["_datasheet_parts"] = parts
    build = build_guidance_block if _full_rules_due() else _short_block
    response["_datasheet_guidance"] = build(parts, context)
    return response
