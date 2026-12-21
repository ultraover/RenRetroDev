# -*- coding: utf-8 -*-
"""Enhance: richer colours and volume for simple 8-bit art, without AI.

    python md_enhance.py run picture.png [--out enhanced.png] [options]
    python md_enhance.py selftest

What it does, only with rules:
  - pixel size: a screenshot blown up 2x, 3x... is brought back to its own
    pixels first (the Sweep needs them);
  - sky: the big flat area that touches the top becomes a gradient in bands,
    darker at the top, lighter near the horizon;
  - volume: every flat area wide enough gets light on one side and shade on
    the other, from its distance to its own border (thin lines, letters and
    small details stay as they are);
  - warm light, cool shade: the shade turns towards blue, the light towards
    yellow, as pixel artists do;
  - coloured outline: a black outline takes a very dark tone of the area it
    surrounds;
  - Mega Drive colours: every ramp is picked on the 512 colours of the
    console at once, so the hue holds from step to step and the Sweep keeps
    the result as it is.
"""
import argparse
import os
import sys

import numpy as np
from PIL import Image
from scipy import ndimage

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from md_color import MD_GRID_RGB  # noqa: E402

LIGHTS = {"top-left": (-1.0, -1.0), "top": (0.0, -1.0), "top-right": (1.0, -1.0)}
DEFAULTS = dict(light="top-left", volume=50, warmth=50, steps=2, sky=True, sky_bands=6,
                outline=True, md_colours=True, dots=False)


# ---------------------------------------------------------------- OKLab
def _lin(c):
    c = np.asarray(c, float) / 255.0
    return np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)


def _srgb(c):
    c = np.clip(c, 0, 1)
    return np.where(c <= 0.0031308, c * 12.92, 1.055 * c ** (1 / 2.4) - 0.055) * 255.0


def rgb2ok(rgb):
    r, g, b = np.moveaxis(_lin(rgb), -1, 0)
    l = np.cbrt(0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b)
    m = np.cbrt(0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b)
    s = np.cbrt(0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b)
    return np.stack([0.2104542553 * l + 0.7936177850 * m - 0.0040720468 * s,
                     1.9779984951 * l - 2.4285922050 * m + 0.4505937099 * s,
                     0.0259040371 * l + 0.7827717662 * m - 0.8086757660 * s], -1)


def ok2rgb(lab):
    L, a, b = np.moveaxis(np.asarray(lab, float), -1, 0)
    l = (L + 0.3963377774 * a + 0.2158037573 * b) ** 3
    m = (L - 0.1055613458 * a - 0.0638541728 * b) ** 3
    s = (L - 0.0894841775 * a - 1.2914855480 * b) ** 3
    r = 4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s
    g = -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s
    bb = -0.0041960863 * l - 0.7034186147 * m + 1.7076147010 * s
    return np.clip(np.round(_srgb(np.stack([r, g, bb], -1))), 0, 255).astype(np.uint8)


_GRID = np.asarray(MD_GRID_RGB, np.uint8).reshape(-1, 3)
_GRID_OK = rgb2ok(_GRID)


def tone(rgb, t, dl, hue):
    """Tone t (-1 shade .. +1 light) of a colour: lightness, the hue turned
    towards blue-violet in the shade and towards yellow in the light, a little
    less chroma in the light."""
    L, a, b = rgb2ok(rgb)
    C = float(np.hypot(a, b))
    h = float(np.degrees(np.arctan2(b, a)))
    L2 = float(np.clip(L + t * dl, 0.05, 0.98))
    target = 265.0 if t < 0 else 85.0
    d = (target - h + 180.0) % 360.0 - 180.0
    turn = abs(t) * hue * (1.0 if t < 0 else 0.5)
    h2 = h + np.sign(d) * min(abs(d), turn)
    C2 = C * (1.0 + 0.25 * (-t if t < 0 else -0.6 * t))
    if C < 0.03:                 # greys and white: a touch of cool or warm
        h2 = target
        C2 = 0.035 * min(1.0, abs(t)) * hue / 25.0 * (1.0 if t < 0 else 0.4)
    return ok2rgb(np.array([L2, C2 * np.cos(np.radians(h2)), C2 * np.sin(np.radians(h2))]))


def on_grid(colours, k=10, weight=3.0):
    """A whole ramp on the Mega Drive colours at once: among the k grid colours
    nearest each step, the path whose changes from step to step follow the
    ramp asked for (steady hue, no stripes); two steps may share a colour."""
    want = [rgb2ok(c) for c in colours]
    cand = [np.argsort(np.linalg.norm(_GRID_OK - w, axis=1))[:k] for w in want]
    cost = [np.linalg.norm(_GRID_OK[cand[0]] - want[0], axis=1)]
    back = []
    for n in range(1, len(want)):
        dab = want[n][1:] - want[n - 1][1:]
        dl = want[n][0] - want[n - 1][0]
        here = np.linalg.norm(_GRID_OK[cand[n]] - want[n], axis=1)
        pa, pb = _GRID_OK[cand[n - 1]], _GRID_OK[cand[n]]
        trans = (np.linalg.norm((pb[None, :, 1:] - pa[:, None, 1:]) - dab, axis=2)
                 + 0.5 * np.abs((pb[None, :, 0] - pa[:, None, 0]) - dl) / weight)
        wrong = ((pb[None, :, 0] - pa[:, None, 0]) * dl < -1e-6) * 1.0
        tot = cost[-1][:, None] + weight * trans + wrong + here[None, :]
        back.append(np.argmin(tot, axis=0))
        cost.append(np.min(tot, axis=0))
    idx = [int(np.argmin(cost[-1]))]
    for b in reversed(back):
        idx.append(int(b[idx[-1]]))
    idx.reverse()
    return [_GRID[cand[n][i]].copy() for n, i in enumerate(idx)]


# ---------------------------------------------------------------- pixel size
def detect_scale(rgba, max_k=6):
    """(k, ox, oy): the size of one picture pixel in a blown-up screenshot and
    where the blocks start; (1, 0, 0) when the picture has its own pixels."""
    rgb = rgba[..., :3].astype(np.int32)
    key = rgb[..., 0] << 16 | rgb[..., 1] << 8 | rgb[..., 2]
    h, w = key.shape
    for k in range(max_k, 1, -1):
        if h < 8 * k or w < 8 * k:
            continue
        for oy in range(k):
            for ox in range(k):
                blk = key[oy:oy + (h - oy) // k * k, ox:ox + (w - ox) // k * k]
                bh, bw = blk.shape[0] // k, blk.shape[1] // k
                b = blk.reshape(bh, k, bw, k)
                same = (b == b[:, :1, :, :1]).all(axis=(1, 3))
                if same.mean() > 0.985:
                    return k, ox, oy
    return 1, 0, 0


def to_native(rgba):
    k, ox, oy = detect_scale(rgba)
    if k == 1:
        return rgba, 1
    h, w = rgba.shape[:2]
    return rgba[oy:oy + (h - oy) // k * k:k, ox:ox + (w - ox) // k * k:k].copy(), k


# ---------------------------------------------------------------- enhance
_BAYER2 = np.array([[0, 2], [3, 1]]) / 4.0 + 0.125


def enhance(rgba, light="top-left", volume=50, warmth=50, steps=2, sky=True, sky_bands=6,
            outline=True, md_colours=True, dots=False):
    """The enhanced picture (same size; RGBA in, RGBA out, transparent pixels
    kept) and a few numbers about what was done."""
    rgba = np.asarray(rgba, np.uint8)
    if rgba.shape[2] == 3:
        rgba = np.dstack([rgba, np.full(rgba.shape[:2], 255, np.uint8)])
    img = rgba[..., :3]
    opaque = rgba[..., 3] >= 128
    h, w = opaque.shape
    out = img.copy()
    key = (img[..., 0].astype(np.int64) << 16 | img[..., 1].astype(np.int64) << 8
           | img[..., 2])
    key[~opaque] = -1
    colours = [int(c) for c in np.unique(key) if c >= 0]
    rgb_of = {c: np.array([(c >> 16) & 255, (c >> 8) & 255, c & 255], np.uint8) for c in colours}
    okL = {c: float(rgb2ok(rgb_of[c])[0]) for c in colours}
    okC = {c: float(np.hypot(*rgb2ok(rgb_of[c])[1:])) for c in colours}
    dark = {c for c in colours if okL[c] < 0.22 and okC[c] < 0.06}     # outline colours
    dl = 0.25 * volume / 100.0
    hue = 0.5 * warmth
    steps = max(1, int(steps))
    yy, xx = np.mgrid[0:h, 0:w]
    lx, ly = LIGHTS.get(light, LIGHTS["top-left"])
    ln = np.array([lx, ly]) / np.hypot(lx, ly)
    stats = {"sky": False, "shaded": 0}

    labels = {c: ndimage.label(key == c) for c in colours}

    # the sky: the biggest area that touches the top, if it is big
    sky_c, sky_lab, best = None, None, 0
    if sky and opaque.all():
        for c in colours:
            if c in dark:
                continue
            lab, _ = labels[c]
            ids = np.unique(lab[0])
            ids = ids[ids > 0]
            if len(ids):
                sizes = ndimage.sum(np.ones_like(lab), lab, ids)
                i = int(np.argmax(sizes))
                if sizes[i] > best:
                    best, sky_c, sky_lab = sizes[i], c, (lab, ids[i])
        if best < 0.25 * h * w:
            sky_c = None
    if sky_c is not None:
        lab, i = sky_lab
        m = lab == i
        rows = np.flatnonzero(m.any(1))
        y0, y1 = rows.min(), rows.max()
        n = max(2, int(sky_bands))
        v = (yy - y0) / max(1, y1 - y0) * (n - 1)
        if dots:
            band = np.floor(v) + (v - np.floor(v) > _BAYER2[yy % 2, xx % 2])
        else:
            band = np.round(v)
        band = np.clip(band, 0, n - 1).astype(int)
        lut = [tone(rgb_of[sky_c], -0.7 + 1.4 * j / (n - 1), max(dl, 0.02) * 1.3, hue * 0.3)
               for j in range(n)]
        if md_colours:
            lut = on_grid(lut)
        out[m] = np.array(lut)[band[m]]
        stats["sky"] = True

    # volume on the wide flat areas
    ramps = {}
    for c in colours:
        if c == sky_c or c in dark:
            continue
        levels = list(range(-steps, steps + 1))
        cs = [tone(rgb_of[c], q / steps, dl, hue) for q in levels]
        if md_colours:
            cs = on_grid(cs)
        ramps[c] = dict(zip(levels, cs))
        if dl <= 0:
            continue
        lab, nl = labels[c]
        for i, sl in enumerate(ndimage.find_objects(lab), start=1):
            if sl is None:
                continue
            ys, xs = sl
            sub = lab[ys, xs] == i
            full = ndimage.binary_fill_holes(sub)
            d = ndimage.distance_transform_edt(np.pad(full, 1))[1:-1, 1:-1]
            if d.max() < 3:            # thin line, letter, small detail
                continue
            R = min(6.0, float(d.max()))
            hgt = ndimage.gaussian_filter(np.sqrt(np.clip(d / R, 0, 1)), 0.8)
            gy, gx = np.gradient(hgt)
            t = np.clip(-(gx * ln[0] + gy * ln[1]) * R * 0.9, -1, 1)
            v = t * steps
            if dots:
                th = _BAYER2[yy[ys, xs] % 2, xx[ys, xs] % 2]
                q = np.floor(v) + (v - np.floor(v) > th)
            else:
                q = np.round(v)
            q = np.clip(q, -steps, steps).astype(int)
            tile = out[ys, xs]
            for lev, col in ramps[c].items():
                tile[sub & (q == lev)] = col
            out[ys, xs] = tile
            stats["shaded"] += 1

    # coloured outline: a dark outline takes a very dark tone of its area
    if outline and ramps:
        is_dark = np.isin(key, list(dark)) if dark else np.zeros_like(opaque)
        best_n = np.zeros(key.shape, int)
        near = np.full(key.shape, -1, np.int64)
        for c in ramps:
            cnt = ndimage.convolve((key == c).astype(int), np.ones((3, 3), int), mode="constant")
            upd = is_dark & (cnt > best_n)
            near[upd] = c
            best_n[upd] = cnt[upd]
        for c in ramps:
            sel = is_dark & (near == c)
            if not sel.any():
                continue
            L, a, b = rgb2ok(rgb_of[c])
            C = float(np.hypot(a, b))
            h0 = float(np.degrees(np.arctan2(b, a))) if C >= 0.03 else 265.0
            d = (265.0 - h0 + 180.0) % 360.0 - 180.0
            h2 = h0 + np.sign(d) * min(abs(d), hue)
            C2 = max(C * 0.8, 0.04)
            oc = ok2rgb(np.array([max(0.16, L * 0.38), C2 * np.cos(np.radians(h2)),
                                  C2 * np.sin(np.radians(h2))]))
            out[sel] = on_grid([oc])[0] if md_colours else oc

    if md_colours:              # the colours left as they were go on the grid too
        u, inv = np.unique(out[opaque], axis=0, return_inverse=True)
        u2 = np.array([on_grid([c])[0] for c in u], np.uint8)
        out[opaque] = u2[inv.reshape(-1)]
    out[~opaque] = img[~opaque]
    res = np.dstack([out, rgba[..., 3]])
    stats["colours_in"] = len(colours)
    stats["colours_out"] = int(len(np.unique(out[opaque], axis=0))) if opaque.any() else 0
    return res, stats


def load(path):
    """RGBA array of a picture file."""
    return np.array(Image.open(path).convert("RGBA"))


def save(rgba, path):
    rgba = np.asarray(rgba, np.uint8)
    if (rgba[..., 3] == 255).all():
        Image.fromarray(rgba[..., :3]).save(path)
    else:
        Image.fromarray(rgba).save(path)


# ---------------------------------------------------------------- selftest
def selftest():
    ok = 0
    total = 0

    def check(cond, text):
        nonlocal ok, total
        total += 1
        ok += bool(cond)
        print(("ok   " if cond else "FAIL ") + text)

    sky = (146, 144, 255)
    img = np.zeros((64, 80, 4), np.uint8)
    img[..., :3] = sky
    img[..., 3] = 255
    img[30:56, 20:50, :3] = (13, 147, 0)          # a flat green block
    img[29, 19:51, :3] = 0                          # its black outline
    img[56, 19:51, :3] = 0
    img[29:57, 19, :3] = 0
    img[29:57, 50, :3] = 0
    img[10, 5:30, :3] = 255                         # a thin white line
    out, st = enhance(img)
    check(st["colours_out"] > st["colours_in"], f"more colours ({st['colours_in']} -> "
          f"{st['colours_out']})")
    check(st["sky"], "the sky is found")
    grid = {tuple(int(v) for v in c) for c in _GRID}
    check(all(tuple(int(v) for v in c) in grid
              for c in np.unique(out[..., :3].reshape(-1, 3), axis=0)),
          "every colour is a Mega Drive colour")
    blk = rgb2ok(out[31:55, 21:49, :3].astype(float))[..., 0]
    check(blk[:4, :4].mean() > blk[-4:, -4:].mean() + 0.03,
          "light from the top left: the top left of the block is lighter")
    check(not (out[29, 25:45, :3] == 0).all(), "the black outline takes a dark green")
    line = out[10, 5:30, :3]
    check(len(np.unique(line, axis=0)) == 1, "the thin line stays one colour")
    check(out[5, 40, 2] != out[60, 40, 2] or out[5, 40, 0] != out[60, 40, 0],
          "the sky changes from top to bottom")
    same, _ = enhance(img, volume=0, warmth=0, sky=False, outline=False, md_colours=False)
    check(np.array_equal(same, img), "everything off: the picture comes back as it was")
    big = np.repeat(np.repeat(img, 3, 0), 3, 1)
    big = np.pad(big, ((1, 0), (2, 0), (0, 0)), mode="edge")
    nat, k = to_native(big)
    check(k == 3 and nat.shape[0] in (64, 65), f"a 3x screenshot is brought back (k={k}, "
          f"{nat.shape[1]}x{nat.shape[0]})")
    spr = img.copy()
    spr[..., 3] = 0
    spr[29:57, 19:51, 3] = 255
    o2, st2 = enhance(spr)
    check(not st2["sky"] and (o2[..., 3] == spr[..., 3]).all()
          and np.array_equal(o2[0, 0], spr[0, 0]),
          "a sprite with transparency: no sky, the transparent pixels stay")
    print(f"\n{ok}/{total} tests passed")
    return 0 if ok == total else 1


def main():
    ap = argparse.ArgumentParser(description="Enhance: richer colours and volume for "
                                 "simple 8-bit art")
    sub = ap.add_subparsers(dest="cmd")
    r = sub.add_parser("run")
    r.add_argument("source")
    r.add_argument("--out")
    r.add_argument("--light", choices=tuple(LIGHTS), default="top-left")
    r.add_argument("--volume", type=int, default=50)
    r.add_argument("--warmth", type=int, default=50)
    r.add_argument("--steps", type=int, default=2)
    r.add_argument("--no-sky", action="store_true")
    r.add_argument("--sky-bands", type=int, default=6)
    r.add_argument("--black-outline", action="store_true")
    r.add_argument("--free-colours", action="store_true")
    r.add_argument("--dots", action="store_true")
    sub.add_parser("selftest")
    a = ap.parse_args()
    if a.cmd == "selftest":
        return selftest()
    if a.cmd != "run":
        ap.print_help()
        return 0
    src, k = to_native(load(a.source))
    out, st = enhance(src, light=a.light, volume=a.volume, warmth=a.warmth, steps=a.steps,
                      sky=not a.no_sky, sky_bands=a.sky_bands, outline=not a.black_outline,
                      md_colours=not a.free_colours, dots=a.dots)
    dest = a.out or os.path.splitext(a.source)[0] + "_enhanced.png"
    save(out, dest)
    print(f"{dest}: {out.shape[1]}x{out.shape[0]} (pixel size {k}), "
          f"{st['colours_in']} -> {st['colours_out']} colours")
    return 0


if __name__ == "__main__":
    sys.exit(main())
