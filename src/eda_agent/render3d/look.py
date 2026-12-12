# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""What makes a board render read as a photograph rather than a model:
the small unevenness of real finishes, and the board's cut edge.

Solder mask is even in colour and gloss, as a fab's is, with only a fine
grain, the rare speck of dust (which dulls its coat) and an orange-peel
skin; over bare laminate the glass cloth's weave shows through it as a
faint grid. Tin lies lumpy on its pads and dulls unevenly; silkscreen ink
is matt and not quite even. The routed edge shows the laminate's glass
plies in pale bands between darker resin, each ply's yarn ends in a row,
the router's grooves along the cut and the mask's thin rim at both faces.

Everything is drawn from seeded noise, so the same board gives the same
picture.
"""

from __future__ import annotations

import math
import numpy as np

#: The solder mask's clear gloss: a faint reflection of the room, as real
#: mask has.
MASK_COAT = 0.75
#: The mask's roughness under its coat.
MASK_ROUGHNESS = 0.52
#: The glass cloth's yarn pitch under the mask, mm (7628 and 2116 cloths
#: are near this).
WEAVE_PITCH_MM = 0.5
#: How much the weave tints the mask over bare laminate: a couple of per cent.
WEAVE_TINT = 0.022
#: Tin and silk roughness at their middle.
TIN_ROUGHNESS = 0.36
SILK_ROUGHNESS = 0.78
#: Full scale of the fine relief plane, mm: microns of orange peel and
#: lumpy tin.
FINE_MM = 0.008
#: How long a tile of the edge texture is along the edge, mm (it repeats).
EDGE_TILE_MM = 12.0


def _unit(a: np.ndarray) -> np.ndarray:
    a = a - a.mean()
    sd = float(a.std())
    return (a / sd if sd > 1e-6 else a).astype(np.float32)


def noise(w: int, h: int, cx: int, cy: int, rng: np.random.Generator) -> np.ndarray:
    """Smooth value noise: random values on a grid of cx x cy cells, eased
    between them; unit spread, h rows by w columns."""
    cx, cy = max(2, int(cx)), max(2, int(cy))
    grid = rng.standard_normal((cy + 1, cx + 1)).astype(np.float32)
    fx = (np.arange(w, dtype=np.float32) / w) * cx
    fy = (np.arange(h, dtype=np.float32) / h) * cy
    i, j = fx.astype(np.int64), fy.astype(np.int64)
    tx, ty = fx - i, fy - j
    tx, ty = tx * tx * (3 - 2 * tx), ty * ty * (3 - 2 * ty)
    g00 = grid[j][:, i]
    g10 = grid[j][:, i + 1]
    g01 = grid[j + 1][:, i]
    g11 = grid[j + 1][:, i + 1]
    a = g00 + (g10 - g00) * tx[None, :]
    b = g01 + (g11 - g01) * tx[None, :]
    return _unit(a + (b - a) * ty[:, None])


def fbm(w: int, h: int, cx: int, cy: int, octaves: int, rng: np.random.Generator) -> np.ndarray:
    """Octaves of noise, each twice as fine and half as strong; unit spread."""
    out = np.zeros((h, w), np.float32)
    amp = 1.0
    for o in range(octaves):
        out += amp * noise(w, h, max(2, int(cx)) << o, max(2, int(cy)) << o, rng)
        amp *= 0.5
    return _unit(out)


def grain(w: int, h: int, rng: np.random.Generator) -> np.ndarray:
    """Fine grain: white noise softened by a 3 x 3 binomial blur; unit spread."""
    raw = rng.standard_normal((h, w)).astype(np.float32)
    k = np.array([1.0, 2.0, 1.0], np.float32)
    s = sum(k[d + 1] * np.roll(raw, d, axis=1) for d in (-1, 0, 1))
    s = sum(k[d + 1] * np.roll(s, d, axis=0) for d in (-1, 0, 1))
    return _unit(s / 16.0)


def _cells(mm: float, length_mm: float) -> int:
    return max(2, int(length_mm / mm))


def weave(w: int, h: int, px_per_mm: float) -> tuple[np.ndarray, float]:
    """The glass cloth's plain weave, texel by texel (about -1.3 .. 0.5),
    and how strongly it may be drawn at this texel size (0 where a texel
    is too coarse to resolve the yarns)."""
    per_pitch = px_per_mm * WEAVE_PITCH_MM
    amp = float(np.clip((per_pitch - 4.0) / 4.0, 0.0, 1.0))
    u = (np.arange(w, dtype=np.float32) / px_per_mm / WEAVE_PITCH_MM)[None, :]
    v = (np.arange(h, dtype=np.float32) / px_per_mm / WEAVE_PITCH_MM)[:, None]
    tau = 2 * math.pi
    bx, by = 0.5 - 0.5 * np.cos(tau * u), 0.5 - 0.5 * np.cos(tau * v)
    over = (np.floor(u).astype(np.int64) + np.floor(v).astype(np.int64)) % 2 == 0
    top = np.where(over, bx, by)
    window = (1 - bx) * (1 - by)
    return (top - 0.5 - 0.8 * window).astype(np.float32), amp


def dust(w: int, h: int, px_per_mm: float, rng: np.random.Generator) -> np.ndarray:
    """Dust on the mask: rare (one speck per 20 cm2), a few tenths of a mm
    across, faint; 0 .. 1."""
    out = np.zeros((h, w), np.float32)
    area_mm2 = (w / px_per_mm) * (h / px_per_mm)
    for _ in range(int(area_mm2 / 2000.0)):
        x, y = rng.uniform(0, w), rng.uniform(0, h)
        r = max(0.7, rng.uniform(0.04, 0.16) * px_per_mm)
        ri = int(math.ceil(r))
        x0, x1 = max(0, int(x) - ri), min(w, int(x) + ri + 1)
        y0, y1 = max(0, int(y) - ri), min(h, int(y) + ri + 1)
        if x0 >= x1 or y0 >= y1:
            continue
        yy, xx = np.mgrid[y0:y1, x0:x1]
        d = np.hypot(xx - int(x), yy - int(y))
        out[y0:y1, x0:x1] += np.where(d <= r, 1 - d / (r + 0.5), 0.0)
    return np.minimum(out, 1.0)


def finish_detail(rgba: np.ndarray, params: np.ndarray, share: dict[str, np.ndarray],
                  px_per_mm: float, seed: int = 11) -> np.ndarray:
    """Give a side picture its finishes' unevenness, in place, and return
    its fine relief plane (uint8, 128 level, FINE_MM full scale).

    ``share`` holds, per texel, how much of it each finish covers (0..1):
    mask_bare (mask over laminate), mask_copper, tin (levelled tin or
    reflowed solder), silk. The picture's own colours and parameters are
    the finishes' plain values; this adds what varies about them."""
    h, w = rgba.shape[:2]
    rng = np.random.default_rng(seed)
    w_mm, h_mm = w / px_per_mm, h / px_per_mm
    mottle = fbm(w, h, _cells(6.0, w_mm), _cells(6.0, h_mm), 3, rng)
    skin = noise(w, h, _cells(0.18, w_mm), _cells(0.18, h_mm), rng)
    fine = grain(w, h, rng)
    specks = dust(w, h, px_per_mm, rng)
    wv, amp = weave(w, h, px_per_mm)

    zero = np.zeros((h, w), np.float32)
    bare = share.get("mask_bare", zero).astype(np.float32)
    over_cu = share.get("mask_copper", zero).astype(np.float32)
    tin = share.get("tin", zero).astype(np.float32)
    silk = share.get("silk", zero).astype(np.float32)
    mask = bare + over_cu

    # Colour, in sRGB terms as the picture is: the mask even but for the
    # finest grain and, over bare laminate, the weave; dust lighter and
    # greyer. Tin a little uneven; ink not quite even.
    k = (1.0 + mask * 0.006 * fine + bare * WEAVE_TINT * amp * wv
         + tin * (0.04 * mottle + 0.03 * fine)
         - silk * 0.04 * np.abs(0.5 * mottle + 0.5 * fine))
    rgb = rgba[..., :3].astype(np.float32) * k[..., None]
    rgb += (mask * specks)[..., None] * np.array([22.0, 18.0, 20.0], np.float32)
    rgba[..., :3] = np.clip(np.rint(rgb), 0, 255).astype(np.uint8)

    # Roughness and gloss: the mask's coat even, dulled only by dust; tin
    # dulling unevenly; ink a little uneven.
    rough = params[..., 0].astype(np.float32) / 255.0
    rough += mask * 0.35 * specks + tin * (0.08 * skin + 0.05 * mottle) + silk * 0.05 * fine
    coat = params[..., 2].astype(np.float32) / 255.0 - mask * 0.5 * specks
    params[..., 0] = np.clip(np.rint(rough * 255), 0, 255).astype(np.uint8)
    params[..., 2] = np.clip(np.rint(coat * 255), 0, 255).astype(np.uint8)

    # Fine relief, as a share of FINE_MM: the mask's orange peel (the
    # weave's yarns barely raise it), tin's lumps, the ink's grain.
    relief = (mask * 0.5 * (22 * skin + 6 * fine + 30 * specks)
              + bare * 0.5 * 5 * amp * wv
              + tin * (40 * skin + 12 * fine)
              + silk * 0.375 * (16 * fine + 8 * skin))
    return np.clip(np.rint(128 + relief), 0, 255).astype(np.uint8)


def edge_texture(thickness_mm: float, mask_rgb: tuple[int, int, int],
                 copper: tuple[tuple[float, float], ...] = (),
                 seed: int = 29) -> tuple[int, int, bytes, bytes, bool]:
    """A routed board edge as it looks up close, one tile EDGE_TILE_MM long
    by the board's thickness (u along the edge, repeating; v from the
    bottom face up): the laminate's glass plies in pale bands between
    darker resin, each ply's yarn ends in a row along it, the router's
    grooves running along the cut, fibres catching the light, and the
    solder mask's thin rim at both faces. Matt, rough, never quite even.
    ``copper`` lists the stack's copper layers as (z0, z1) mm from the
    bottom face: pulled back from a routed edge, each leaves a seam of
    resin and shows through the laminate as a brown shadow a few times
    its own thickness wide. Rows bottom up, as the tracer reads them."""
    px = 160.0
    w = int(EDGE_TILE_MM * px)
    h = int(np.clip(thickness_mm * px, 48, 1024))
    rng = np.random.default_rng(seed)
    # Plies: a 1.6 mm board is about eight 7628 plies; thinner boards fewer.
    plies = float(np.clip(round(thickness_mm / 0.19), 2, 14))
    mottle = fbm(w, h, 10, 3, 3, rng)
    fine = grain(w, h, rng)
    # Grooves along the cut: correlated over millimetres along it, a few
    # hundredths across.
    grooves = noise(w, h, 6, max(2, int(thickness_mm / 0.03)), rng)
    phase = rng.uniform(0, 2 * math.pi, int(plies) + 1)
    pitch_mm = 0.5
    rim = 0.025 / thickness_mm
    u_mm = (np.arange(w, dtype=np.float32) / px)[None, :]
    v = ((np.arange(h, dtype=np.float32) + 0.5) / h)[:, None]
    p = v * plies
    ply = np.clip(np.floor(p).astype(np.int64), 0, len(phase) - 1)
    across = np.clip(np.abs((p - np.floor(p)) - 0.5) * 2, 0, 1)
    wave = np.cos(2 * math.pi * u_mm / pitch_mm + phase[ply])
    yarn = np.clip(1 - across * across * (1.4 - 0.4 * wave), 0, 1)
    glass = np.array([196.0, 194.0, 160.0], np.float32)
    resin = np.array([174.0, 168.0, 126.0], np.float32)
    mix = np.clip(0.55 + 0.45 * yarn, 0, 1)[..., None]
    k = (1 + 0.025 * mottle + 0.03 * fine + 0.012 * grooves)[..., None]
    rgb = (glass * mix + resin * (1 - mix)) * k
    z = v * thickness_mm
    for z0, z1 in copper:
        seam = ((z >= z0) & (z < z1)).astype(np.float32)
        shade = np.exp(-((z - (z0 + z1) / 2) / max(0.03, 2.5 * (z1 - z0))) ** 2)
        rgb = rgb * (1 - seam[..., None]) + resin * k * seam[..., None]
        rgb = rgb - shade[..., None] * np.array([34.0, 36.0, 30.0], np.float32)
    rough = np.clip(0.86 - 0.12 * yarn + 0.05 * fine, 0.55, 1.0)
    coat = np.zeros((h, w), np.float32)
    height = 128 + 26 * grooves + 14 * yarn + 8 * fine
    face = np.broadcast_to((v < rim) | (v > 1 - rim), (h, w))
    km = (1 + 0.03 * mottle)[..., None]
    rgb = np.where(face[..., None], np.array(mask_rgb, np.float32) * km, rgb)
    rough = np.where(face, 0.5, rough)
    coat = np.where(face, 0.4, coat)
    height = np.where(face, 140.0, height)
    rgba = np.dstack([np.clip(np.rint(rgb), 0, 255), np.full((h, w), 255.0)]).astype(np.uint8)
    params = np.dstack([np.clip(np.rint(rough * 255), 0, 255), np.zeros((h, w)),
                        np.clip(np.rint(coat * 255), 0, 255),
                        np.clip(np.rint(height), 0, 255)]).astype(np.uint8)
    return (w, h, np.ascontiguousarray(rgba).tobytes(),
            np.ascontiguousarray(params).tobytes(), True)


def box_share(mask: np.ndarray, k: int) -> np.ndarray:
    """How much of each k x k block a boolean picture covers, 0..1."""
    if k <= 1:
        return mask.astype(np.float32)
    h, w = mask.shape[0] // k * k, mask.shape[1] // k * k
    m = mask[:h, :w].astype(np.float32)
    return m.reshape(h // k, k, w // k, k).mean(axis=(1, 3))

