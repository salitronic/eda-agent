# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""The engineering calculators (pcb_calc_*) as the Altium backend registers them.

Pure arithmetic over design/*: nothing here reaches the bridge. Registered
from register_pcb_tools at the point they always held in its listing.
"""

import math
from typing import Any, Optional

from .pcb import _TERMINATION_DEFAULTS


def _register_calculators(mcp):
    @mcp.tool()
    async def pcb_calc_impedance(
        geometry: str,
        width_mils: float,
        dielectric_height_mils: float,
        dielectric_constant: float = 4.2,
        copper_oz: float = 1.0,
        spacing_mils: float = 0.0,
    ) -> dict[str, Any]:
        """Characteristic impedance of a PCB trace (IPC-2141 microstrip and
        stripline, Wadell coupling for pairs). Pure math, about +/-10%:
        fine for choosing widths; the fab's field solver has the final
        word. Read real heights and Er with pcb_get_layer_stackup first
        rather than assuming FR-4.

        Args:
            geometry: "microstrip", "microstrip_diff", "stripline" or
                "stripline_diff".
            width_mils: Track width; for a pair, each conductor's.
            dielectric_height_mils: Microstrip: trace to plane below.
                Stripline: total between the two planes.
            dielectric_constant: Er (default 4.2, FR-4).
            copper_oz: Copper weight; 1 oz = 1.378 mil thick (default 1).
            spacing_mils: Edge-to-edge gap of a pair.

        Returns:
            Inputs echoed, ``thickness_mils``, ``z0_ohms``, ``zdiff_ohms``
            (pairs) and ``propagation_delay_ps_per_inch``.
        """
        import math
        geometry = geometry.strip().lower()
        valid = ("microstrip", "microstrip_diff",
                 "stripline", "stripline_diff")
        if geometry not in valid:
            return {"ok": False,
                    "reason": "geometry must be one of " + ", ".join(valid)}
        if width_mils <= 0 or dielectric_height_mils <= 0:
            return {"ok": False,
                    "reason": "width_mils and dielectric_height_mils must be > 0"}
        if dielectric_constant <= 0:
            return {"ok": False,
                    "reason": "dielectric_constant must be > 0"}
        is_diff = geometry.endswith("_diff")
        if is_diff and spacing_mils <= 0:
            return {"ok": False,
                    "reason": "spacing_mils must be > 0 for differential geometries"}

        # The two forward formulas live in design/impedance_sizing.py,
        # where trace_width_for_impedance already inverts them. They
        # were inlined here as well, character for character, so the
        # IPC-2141 constants were stated twice with nothing enforcing
        # agreement: the same defect as the mils-to-mm factor in task
        # #43, and the reason calc.py can now offer this tool without
        # becoming a third copy.
        from ..design.impedance_sizing import z0_microstrip, z0_stripline
        from ..units import OZ_TO_MILS

        w = float(width_mils)
        h = float(dielectric_height_mils)
        er = float(dielectric_constant)
        t = copper_oz * OZ_TO_MILS          # copper thickness, mils

        if geometry.startswith("microstrip"):
            z0 = z0_microstrip(w, h, er, copper_oz=copper_oz)
            er_eff = (er + 1.0) / 2.0
        else:
            # Symmetric stripline (trace centered between two planes,
            # h is the FULL dielectric thickness between planes).
            z0 = z0_stripline(w, h, er, copper_oz=copper_oz)
            er_eff = er

        # The same validity check the other copy of this tool applies.
        #
        # Shared rather than restated for the reason the constants above
        # are shared: this tool exists twice, here for Altium and in
        # tools/calc.py for KiCad and EasyEDA. Guarding only one of them
        # left this one still returning a NEGATIVE impedance as a
        # success, which is precisely the drift the comment above warns
        # about.
        from ..design.impedance_sizing import impedance_validity

        checked = impedance_validity(z0, w, h, er)
        if not checked["usable"]:
            return {
                "ok": False,
                "reason": checked["reason"],
                "geometry": geometry,
                "width_mils": w,
                "dielectric_height_mils": h,
                "width_to_height_ratio": checked["width_to_height_ratio"],
            }

        # Propagation delay: c0 = 11.8 in/ns in vacuum;
        # tpd = sqrt(er_eff) / c0 = sqrt(er_eff) * 1000 / 11.8 ps/in
        tpd = math.sqrt(er_eff) * 1000.0 / 11.8

        out: dict[str, Any] = {
            "ok": True,
            "geometry": geometry,
            "width_mils": w,
            "dielectric_height_mils": h,
            "dielectric_constant": er,
            "thickness_mils": round(t, 3),
            "z0_ohms": round(z0, 1),
            "propagation_delay_ps_per_inch": round(tpd, 2),
            "width_to_height_ratio": checked["width_to_height_ratio"],
        }
        if checked["outside_validity_range"]:
            out["outside_validity_range"] = True
            out["accuracy_warning"] = checked["warning"]
        if is_diff:
            # Same reasoning as the Z0 formulas above: the coupling
            # factor was stated here AND in impedance_sizing, where the
            # inverse solver uses it. Two copies of a Wadell
            # approximation is two chances to edit one of them.
            from ..design.impedance_sizing import diff_coupling_factor

            s = float(spacing_mils)
            out["spacing_mils"] = s
            out["zdiff_ohms"] = round(
                2.0 * z0 * diff_coupling_factor(geometry, s, h), 1)
        return out

    @mcp.tool()
    async def pcb_calc_trace_width_for_impedance(
        target_ohms: float,
        geometry: str,
        dielectric_height_mils: float,
        dielectric_constant: float = 4.2,
        copper_oz: float = 1.0,
        spacing_mils: float = 0.0,
    ) -> dict[str, Any]:
        """Trace WIDTH to hit a target impedance (inverse of pcb_calc_impedance).

        Inverts the same IPC-2141 / Wadell forms, so it round-trips with
        the forward calculation. Offline, about +/-10 %: the fab's field
        solver has the final word. Read real heights and Er with
        ``pcb_get_layer_stackup``.

        Args:
            target_ohms: Single-ended Z0 for ``microstrip``/``stripline``, or
                the differential Zdiff for ``microstrip_diff``/
                ``stripline_diff``.
            geometry: One of microstrip, microstrip_diff, stripline,
                stripline_diff.
            dielectric_height_mils: Trace-to-plane height (microstrip) or full
                between-plane thickness (stripline).
            dielectric_constant: er (default 4.2 FR-4).
            copper_oz: Copper weight for trace thickness (default 1.0).
            spacing_mils: Edge-to-edge gap (required for ``*_diff``).

        Returns:
            ``{"ok": True, "width_mils", "single_ended_z0_ohms", "feasible",
            ...}`` (feasible False when the target needs a width <= 0: raise the
            dielectric height or lower the target), or ``{"ok": False, ...}``.
        """
        from ..design.impedance_sizing import trace_width_for_impedance
        try:
            r = trace_width_for_impedance(
                target_ohms, geometry, dielectric_height_mils,
                dielectric_constant=dielectric_constant, copper_oz=copper_oz,
                spacing_mils=spacing_mils)
        except ValueError as exc:
            return {"ok": False, "reason": str(exc)}
        out: dict[str, Any] = {
            "ok": True,
            "geometry": r.geometry,
            "target_ohms": target_ohms,
            "feasible": r.feasible,
            "width_mils": round(r.width_mils, 2),
            "single_ended_z0_ohms": round(r.single_ended_z0_ohms, 1),
            "dielectric_height_mils": dielectric_height_mils,
            "dielectric_constant": dielectric_constant,
        }
        if r.geometry.endswith("_diff"):
            out["spacing_mils"] = spacing_mils
        out["summary"] = (
            f"{target_ohms:g} ohm {r.geometry}: "
            + (f"width {r.width_mils:.2f} mil" if r.feasible else
               "infeasible (target too high for this stackup)"))
        return out

    @mcp.tool()
    async def pcb_calc_termination(
        length_mils: float,
        rise_time_ns: float,
        z0_ohms: Optional[float] = None,
        dielectric_constant: Optional[float] = None,
        geometry: str = "microstrip",
        driver_impedance_ohms: Optional[float] = None,
        vcc: float = 0.0,
        width_mils: float = 0.0,
        dielectric_height_mils: Optional[float] = None,
        length_fraction: float = 1.0 / 6.0,
        multi_load: bool = False,
        z0: Optional[float] = None,
        er: Optional[float] = None,
        driver_impedance: Optional[float] = None,
        height_mils: Optional[float] = None,
    ) -> dict[str, Any]:
        """Decide if a net needs termination and size the resistor(s).

        Offline. A net is electrically long when its one-way flight time
        exceeds ``length_fraction`` of the rise time (Johnson & Graham's
        1/6 by default). Microstrip Er_eff is Hammerstad when width and
        height are given, else 0.475*Er+0.67.

        Args:
            length_mils: Routed (or estimated) net length.
            rise_time_ns: Signal edge rate (the driver's 10-90 % rise time).
            z0_ohms: Line characteristic impedance (size it with
                ``pcb_calc_impedance``; default 50).
            dielectric_constant: er (default 4.2 FR-4).
            geometry: ``microstrip`` or ``stripline``.
            driver_impedance_ohms: Driver output impedance, subtracted for the
                series value (``Rs = Z0 - Rdriver``).
            vcc: Supply rail; enables the Thevenin split option when > 0.
            width_mils, dielectric_height_mils: Microstrip geometry for the
                Hammerstad Er_eff (optional; falls back to the approximation).
            length_fraction: Electrically-long threshold (default 1/6).
            multi_load: True for a bus / multi-receiver net (recommends
                far-end Thevenin/parallel instead of source series).
            z0, er, driver_impedance, height_mils: the EasyEDA and KiCad
                spellings of the same four values; giving both spellings
                with different values is refused.

        Returns:
            ``ok``, ``needs_termination``, ``recommended``,
            ``critical_length_mils``, ``flight_time_ns``, ``options`` (ideal
            and nearest-E24 values per scheme), ``summary``.
        """
        from ..design.signal_integrity import recommend_termination
        try:
            # The terse spellings are what the EasyEDA and KiCad builds
            # take, so accepting both here means one call works on any
            # backend.
            #
            # Preferring the alias unconditionally was the first attempt
            # and it is wrong: a caller passing z0_ohms=75 and z0=50
            # would have silently been given 50 and told it succeeded.
            # These name ONE quantity, so disagreement is a mistake in
            # the call and the only safe answer is to say so.
            # The defaults moved OUT of the signature and into
            # _TERMINATION_DEFAULTS so that "not supplied" is
            # distinguishable from "supplied, and happens to equal the
            # default". Detecting the conflict any other way needs a
            # comparison against the default value, and that silently
            # misses the case where the caller passed exactly it: the
            # first version of this passed every test except the one
            # that supplied dielectric_constant=4.2 alongside a
            # disagreeing er, which is precisely the call a client
            # written for another backend makes. Behaviour is unchanged
            # for every caller; only the advertised default moves into
            # the docstring.
            resolved = {}
            for terse, terse_name, verbose, verbose_name in (
                    (z0, "z0", z0_ohms, "z0_ohms"),
                    (er, "er", dielectric_constant, "dielectric_constant"),
                    (driver_impedance, "driver_impedance",
                     driver_impedance_ohms, "driver_impedance_ohms"),
                    (height_mils, "height_mils",
                     dielectric_height_mils, "dielectric_height_mils")):
                if (terse is not None and verbose is not None
                        and terse != verbose):
                    return {"ok": False, "reason": (
                        f"{verbose_name}={verbose} and {terse_name}="
                        f"{terse} were both given and disagree; they are "
                        f"the same quantity, so pass one")}
                given = verbose if verbose is not None else terse
                resolved[verbose_name] = (
                    given if given is not None
                    else _TERMINATION_DEFAULTS[verbose_name])
            z0_ohms = resolved["z0_ohms"]
            dielectric_constant = resolved["dielectric_constant"]
            driver_impedance_ohms = resolved["driver_impedance_ohms"]
            dielectric_height_mils = resolved["dielectric_height_mils"]
            adv = recommend_termination(
                length_mils, rise_time_ns, z0_ohms, dielectric_constant,
                geometry=geometry,
                driver_impedance=driver_impedance_ohms or None,
                vcc=vcc or None,
                width_mils=width_mils or None,
                height_mils=dielectric_height_mils or None,
                fraction=length_fraction, multi_load=multi_load)
        except ValueError as exc:
            return {"ok": False, "reason": str(exc)}
        options: dict[str, Any] = {}
        if adv.series is not None:
            options["series"] = {
                "r_ohms": round(adv.series.r_series, 2),
                "r_e24": adv.series.r_series_e24}
        if adv.parallel is not None:
            options["parallel"] = {
                "r_ohms": round(adv.parallel.r_parallel, 2),
                "r_e24": adv.parallel.r_parallel_e24}
        if adv.thevenin is not None:
            options["thevenin"] = {
                "r_pullup_ohms": round(adv.thevenin.r_pullup, 2),
                "r_pulldown_ohms": round(adv.thevenin.r_pulldown, 2),
                "r_pullup_e24": adv.thevenin.r_pullup_e24,
                "r_pulldown_e24": adv.thevenin.r_pulldown_e24,
                "v_bias": round(adv.thevenin.v_bias, 3),
                "static_power_w": round(adv.thevenin.static_power_w, 4)}
        if adv.ac is not None:
            options["ac"] = {
                "r_ohms": round(adv.ac.r_parallel, 2),
                "r_e24": adv.ac.r_parallel_e24,
                "capacitance_pf": round(adv.ac.capacitance_f * 1e12, 1)}
        return {
            "ok": True,
            "needs_termination": adv.needs_termination,
            "recommended": adv.recommended,
            "electrically_long": adv.electrical.electrically_long,
            "critical_length_mils": round(adv.electrical.critical_length_mils, 1),
            "flight_time_ns": round(adv.electrical.flight_time_ns, 4),
            "delay_ratio": round(adv.electrical.delay_ratio, 2),
            "options": options,
            "summary": adv.note,
        }

    @mcp.tool()
    async def pcb_calc_length_match(
        lengths: Optional[dict[str, float]] = None,
        skew_budget_ps: float = 0.0,
        rise_time_ns: float = 0.0,
        match_fraction: float = 0.1,
        dielectric_constant: float = 4.2,
        geometry: str = "stripline",
        width_mils: float = 0.0,
        dielectric_height_mils: float = 0.0,
    ) -> dict[str, Any]:
        """Length-match tolerance and serpentine compensation for a bus / pair.

        Turns a timing budget into the length window the routing must hold
        and, given routed lengths, the serpentine each net needs (lay it
        with pcb_tune_length). Offline. Propagation uses the effective
        dielectric constant (stripline = Er; microstrip reduced).

        The skew budget is taken from ``skew_budget_ps`` if > 0, else from
        ``match_fraction * rise_time_ns`` (the "match to within 10-20 % of the
        edge" rule).

        Args:
            lengths: Optional ``{net: length_mils}`` of routed lengths; when
                given, returns a per-net match report targeting the longest net.
            skew_budget_ps: Allowed skew in ps (e.g. a DDR byte-lane budget).
            rise_time_ns: Edge rate, used with ``match_fraction`` if no ps budget.
            match_fraction: Fraction of the rise time allowed as skew (default 0.1).
            dielectric_constant: er (default 4.2 FR-4).
            geometry: ``stripline`` (default) or ``microstrip``.
            width_mils, dielectric_height_mils: Microstrip geometry for the
                Hammerstad Er_eff (optional).

        Returns:
            ``{"ok": True, "er_eff", "t_pd_ps_per_mil", "skew_budget_ps",
            "tolerance_mils", "members"?: [{net, length_mils, mismatch_mils,
            skew_ps, compensation_mils, within_tolerance}], "target_length_mils"?,
            "worst_skew_ps"?, "all_matched"?, "summary"}``.
        """
        from ..design.length_matching import assess_length_match
        try:
            res = assess_length_match(
                dielectric_constant=dielectric_constant, geometry=geometry,
                width_mils=width_mils or None,
                dielectric_height_mils=dielectric_height_mils or None,
                skew_budget_ps=skew_budget_ps or None,
                rise_time_ns=rise_time_ns or None,
                match_fraction=match_fraction,
                lengths=lengths or None)
        except ValueError as exc:
            return {"ok": False, "reason": str(exc)}
        tol = res["tolerance_mils"]
        out: dict[str, Any] = {
            "ok": True,
            "er_eff": round(res["er_eff"], 3),
            "t_pd_ps_per_mil": round(res["t_pd_ps_per_mil"], 4),
            "skew_budget_ps": res["skew_budget_ps"],
            "tolerance_mils": round(tol, 2) if tol is not None else None,
            # Which geometry produced the delay. A stripline uses er
            # directly and a microstrip an effective er near half of it,
            # so the two differ by roughly a quarter on every length
            # converted here. This defaults to stripline while
            # pcb_calc_termination defaults to microstrip, and neither
            # reply used to say so.
            "geometry": geometry,
            "dielectric_constant": dielectric_constant,
            "geometry_note": (
                f"delay computed for {geometry}. A stripline uses er "
                f"directly and a microstrip uses an effective er near "
                f"half of it, so the two differ by roughly a quarter. "
                f"Pass geometry explicitly if this board is not "
                f"{geometry}."),
        }
        rep = res.get("report")
        if rep is not None:
            out["target_length_mils"] = rep.target_length_mils
            out["worst_skew_ps"] = round(rep.worst_skew_ps, 3)
            out["all_matched"] = rep.all_matched
            out["members"] = [
                {"net": m.name, "length_mils": m.length_mils,
                 "mismatch_mils": round(m.mismatch_mils, 2),
                 "skew_ps": round(m.skew_ps, 3),
                 "compensation_mils": round(m.compensation_mils, 2),
                 "within_tolerance": m.within_tolerance}
                for m in rep.members]
            n_bad = sum(1 for m in rep.members if not m.within_tolerance)
            out["summary"] = (
                f"target {rep.target_length_mils:.0f} mils, worst skew "
                f"{rep.worst_skew_ps:.1f} ps"
                + (f", {n_bad} net(s) over the {tol:.0f}-mil window"
                   if tol is not None and n_bad else
                   (", all matched" if tol is not None else "")))
        else:
            out["summary"] = (
                f"match window {tol:.1f} mils for a {res['skew_budget_ps']:.1f} ps "
                f"budget on {geometry}" if tol is not None else
                f"no budget given ({geometry}, {res['t_pd_ps_per_mil']:.3f} ps/mil)")
        return out

    @mcp.tool()
    async def pcb_calc_thermal_vias(
        drill_mm: float,
        board_thickness_mm: Optional[float] = None,
        length_mm: Optional[float] = None,
        plating_um: float = 25.0,
        filled_copper: bool = False,
        k_cu: float = 385.0,
        power_w: float = 0.0,
        delta_t_c: float = 0.0,
        target_k_per_w: float = 0.0,
        via_count: int = 0,
    ) -> dict[str, Any]:
        """Size a thermal-via field under a power pad, or score a given
        ``via_count``. Each barrel conducts ``R = L / (k * A)`` and the vias
        add in parallel. The target is ``target_k_per_w``, or ``power_w``
        with a ``delta_t_c`` budget. Pure math, no Altium; copper spreading
        in the pad and plane is assumed good.

        Args:
            drill_mm: Finished via drill diameter.
            board_thickness_mm: Conduction length, from the top layer to the
                heat-spreading plane (full thickness for a bottom plane).
                The EasyEDA and KiCad builds spell this ``length_mm``;
                either is accepted.
            length_mm: Alias for ``board_thickness_mm``.
            plating_um: Barrel plating thickness in microns.
            filled_copper: True for a copper-filled via (full-circle copper),
                False for an unfilled / resin-filled barrel (annulus only).
            k_cu: Copper thermal conductivity, W/(m.K) (default 385).
            power_w: Dissipation, for the target (with ``delta_t_c``) and the
                realized temperature rise.
            delta_t_c: Allowed rise across the via field.
            target_k_per_w: Explicit target array resistance.
            via_count: Score this exact count instead of solving one.

        Returns:
            ``{"ok": True, "via_count", "single_via_k_per_w", "array_k_per_w",
            "target_k_per_w", "temp_rise_c", "barrel_area_mm2", "summary"}``.
        """
        from ..design.thermal_vias import assess_thermal_vias
        from .calc import _either
        try:
            board_thickness_mm = _either(
                "board_thickness_mm", board_thickness_mm,
                "length_mm", length_mm)
            rep = assess_thermal_vias(
                drill_mm, plating_um, board_thickness_mm,
                filled_copper=filled_copper, k_cu=k_cu,
                power_w=power_w or None, delta_t_c=delta_t_c or None,
                target_k_per_w=target_k_per_w or None,
                via_count=via_count or None)
        except ValueError as exc:
            return {"ok": False, "reason": str(exc)}
        rise = (f", {rep.temp_rise_c:.1f} C rise"
                if rep.temp_rise_c is not None else "")
        return {
            "ok": True,
            "via_count": rep.via_count,
            "single_via_k_per_w": round(rep.single_via_k_per_w, 1),
            "array_k_per_w": round(rep.array_k_per_w, 2),
            "target_k_per_w": (round(rep.target_k_per_w, 2)
                               if rep.target_k_per_w is not None else None),
            "temp_rise_c": (round(rep.temp_rise_c, 2)
                            if rep.temp_rise_c is not None else None),
            "barrel_area_mm2": round(rep.barrel_area_mm2, 4),
            "summary": (
                f"{rep.via_count} via(s) -> {rep.array_k_per_w:.1f} K/W"
                f" ({rep.single_via_k_per_w:.0f} K/W each){rise}"),
        }

    @mcp.tool()
    async def pcb_calc_track_current_capacity(
        width_mils: float,
        copper_oz: float = 1.0,
        layer: str = "external",
        length_mils: float = 0.0,
        delta_t_c: float = 10.0,
    ) -> dict[str, Any]:
        """IPC-2221 current-carrying capacity for a PCB track.

        Offline math. ``I = k (dT)^0.44 (h w)^0.725`` in mils and degrees
        C, with k 0.048 external and 0.024 internal, at rises of 1, 5,
        10, 20 and 30 C. A length adds DC resistance (annealed copper,
        20 C) and the voltage drop at each current.

        Args:
            width_mils: Track width in mils.
            copper_oz: Copper weight in oz/ft² (1 oz = 1.378 mil).
            layer: ``"external"`` (default) or ``"internal"``.
            length_mils: If > 0, also return resistance and voltage drop.
            delta_t_c: The temperature rise asked about, in C (10 by
                default). The 1, 5, 10, 20 and 30 C table is returned too.

        Returns:
            ``width_mils``, ``copper_oz``, ``thickness_mils``, ``layer``,
            ``delta_t_c`` with ``current_a`` for it, ``current_amps``
            (keys ``1c`` ... ``30c``), and with a length
            ``resistance_mohm`` and ``voltage_drop_mv``.
        """
        if width_mils <= 0:
            return {"ok": False, "reason": "width_mils must be > 0"}
        if copper_oz <= 0:
            return {"ok": False, "reason": "copper_oz must be > 0"}
        if not 0 < delta_t_c < math.inf:
            return {"ok": False, "reason": "delta_t_c must be a positive number"}
        layer_norm = layer.strip().lower()
        if layer_norm not in ("external", "internal"):
            return {"ok": False,
                    "reason": "layer must be 'external' or 'internal'"}

        from ..units import OZ_TO_MILS

        thickness_mils = copper_oz * OZ_TO_MILS
        k = 0.024 if layer_norm == "internal" else 0.048
        b = 0.44
        c = 0.725
        hw_c = (thickness_mils * width_mils) ** c

        rises = (1, 5, 10, 20, 30)
        current = {f"{t}c": round(k * (t ** b) * hw_c, 3) for t in rises}
        out: dict[str, Any] = {
            "ok": True,
            "width_mils": width_mils,
            "copper_oz": copper_oz,
            "thickness_mils": round(thickness_mils, 3),
            "layer": layer_norm,
            "delta_t_c": delta_t_c,
            "current_a": round(k * hw_c * delta_t_c ** b, 3),
            "current_amps": current,
        }
        if length_mils > 0:
            from ..design.trace_sizing import trace_resistance_mohm
            r_ohm = trace_resistance_mohm(
                width_mils, copper_oz, length_mils) / 1000.0
            out["resistance_mohm"] = round(r_ohm * 1000.0, 4)
            out["voltage_drop_mv"] = {
                k_: round(current[k_] * r_ohm * 1000.0, 3) for k_ in current
            }
        return out

    @mcp.tool()
    async def pcb_calc_trace_width_for_current(
        current_amps: Optional[float] = None,
        copper_oz: float = 1.0,
        delta_t_c: float = 10.0,
        layer: str = "external",
        margin: float = 0.2,
        length_mils: float = 0.0,
        current_a: Optional[float] = None,
    ) -> dict[str, Any]:
        """Minimum track WIDTH to carry a target current (inverse IPC-2221).

        Offline. Solves ``I = k * dT^0.44 * (h*w)^0.725`` for ``w`` with the
        constants of pcb_calc_track_current_capacity (``k = 0.048`` external,
        ``0.024`` internal, ``h = copper_oz * 1.378 mils``).

        Args:
            current_amps: Target current the track must carry.
            current_a: Alias for ``current_amps``.
            copper_oz: Copper weight, oz/ft^2 (0.5 / 1.0 / 2.0 / 3.0).
            delta_t_c: Allowed temperature rise above ambient (10 degC is a
                common conservative budget; 20-30 degC for tight boards).
            layer: ``"external"`` (top/bottom) or ``"internal"`` (inner; needs
                ~2.6x the width for the same rise).
            margin: Fractional widening above the bare IPC minimum for the
                recommendation (default 0.2 = 20 %).
            length_mils: If > 0, also returns DC resistance and voltage drop at
                the recommended width.

        Returns:
            ``{"ok": True, "min_width_mils", "recommended_width_mils",
            "copper_oz", "delta_t_c", "layer", ...optional resistance/drop}``
            or ``{"ok": False, "reason": ...}``.
        """
        from ..design.trace_sizing import trace_width_for_current
        from .calc import _either
        try:
            current_amps = _either("current_amps", current_amps,
                                   "current_a", current_a)
            r = trace_width_for_current(
                current_amps, copper_oz=copper_oz, delta_t_c=delta_t_c,
                layer=layer, margin=margin, length_mils=length_mils)
        except ValueError as exc:
            return {"ok": False, "reason": str(exc)}
        out: dict[str, Any] = {
            "ok": True,
            "current_amps": current_amps,
            "min_width_mils": round(r.min_width_mils, 3),
            "recommended_width_mils": r.recommended_width_mils,
            "copper_oz": copper_oz,
            "delta_t_c": delta_t_c,
            "layer": r.layer,
            "summary": (
                f"{current_amps:g} A at {delta_t_c:g} degC rise ({r.layer}, "
                f"{copper_oz:g} oz): min {r.min_width_mils:.1f} mil, "
                f"use {r.recommended_width_mils:g} mil"),
        }
        if r.resistance_mohm is not None:
            out["resistance_mohm"] = round(r.resistance_mohm, 4)
            out["voltage_drop_mv"] = round(r.voltage_drop_mv, 3)
        return out
