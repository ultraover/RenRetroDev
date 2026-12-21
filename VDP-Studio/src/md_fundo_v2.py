# -*- coding: utf-8 -*-
"""Mega Drive background tool: measure, sample, choose, emit.

Flow
----
  python md_fundo_v2.py measure --photos photos/ --grid grid.txt
  python md_fundo_v2.py sample  --source wall.png
  python md_fundo_v2.py choose D --samples wall
  python md_fundo_v2.py emit   --samples wall --name wall

The idea: palette and tile count are one problem. The tool measures, proposes
four complete results (image rebuilt from the tiles, which is what the ROM will
show), you choose, and the answer becomes the default for the next run.

Conventions
-----------
- Every color is snapped to the real 512-color Mega Drive grid
  (levels 0, 52, 87, 116, 144, 172, 206, 255). These are exactly the values the
  rescomp converter reads without loss, so the snap here is what guarantees the
  final on-screen color.
- Index 0 is always the plane "backdrop": on the MD pixel 0 of a plane is
  transparent. With transparency = no, the backdrop gets color 0 and the art
  may use index 0 with no hole. With transparency = yes, the art uses 1..15 and
  0 is a hole.
- N palettes = N sets of 16 colors in CRAM. The palette is chosen PER TILE,
  not per band: every tile tries all candidates and keeps the one that paints
  it with the lowest error, then each palette is rebuilt from the tiles that
  picked it and the assignment is repeated until it stops improving. That is
  what the map entry allows (bits 13-14 select the palette of that tile), so
  the horizontal bands are only the starting guess. The indexed PNG carries
  the palette in bits 4-5 of each pixel (the format rescomp reads).
- Before the first question the tool prints what the image asks for: how many
  colors it has (in the file and after the snap to the MD grid) and how many
  unique 8x8 tiles the image holds, including the worst 320x240 view. The view
  is measured with a sliding window (8 px per step, from the top to the last
  complete window), with identical and mirrored tiles counted once. That is the
  size of the problem the answers have to deal with.
- The eight setup questions (palettes, palette source, mode, transparency,
  dithering, scroll, resize, tile cap) are ALWAYS asked. Skipping them requires --no-ask, which exists
  only for an explicit "no questions, just the result". A previous answer is
  never offered as the prompt default: the default shown is the factory value,
  and the stored profile is only the fallback used by --no-ask.
- Question 6 asks whether the image is a background that scrolls; the answer
  suggests question 7 (resize): a scrolling plane follows the screen height
  (224), a still image follows the screen width (320). "none" keeps the pixels.
  Any size works too: 400x (width 400, aspect ratio kept), x300 (height 300,
  aspect kept) or 400x300 (both sides). Question 7b picks the method: nearest
  (default, adds no colour), bilinear, bicubic, lanczos or area.
- Question 8 asks for the maximum number of unique tiles the final image may
  have; every sample is cut to that ceiling (0 = no limit). The cap is a hard
  budget, so it wins over the recipe's own target. Question 8b asks where the
  cap applies: the whole image (every tile of the picture counted once) or each
  320x240 view (a per-view budget, for a background the ROM streams while the
  camera moves). With "view" the image may hold more tiles than the cap as
  long as no single 320x240 sliding window passes it, at every camera position.
  Tiles are compared by their 4-bit colour indices; palette and normal/shadow
  priority are map attributes and do not make a different tile.
- shadow/highlight are alternative copies of the SAME palette slots: the ROM
  keeps both sets and the code rewrites the CRAM when it wants the flash, so a
  variant never consumes a slot. Load the normal set once, then swap.
- report.md measures the final image again from its 4-bit colour indices: a
  320x240 window sliding 8 px at a time (all camera positions), identical and
  mirrored tiles counted once, with the peak count, its X/Y coordinates and the
  cap check. The preflight number is only the source-drawing estimate.
- An alpha channel is composited on white (or --bg-color RRGGBB); it is never
  dropped, because PIL would write black wherever the pixel is transparent.
- When a side is over 512 px (the biggest plane), question 9 asks whether to
  split the image into segments, shrink it to fit, or keep the resolution
  ("none"). "none" knowingly breaks the plane limit: the tool reports it and
  leaves the workaround to the ROM. Split cuts the image into
  the fewest pieces that fit, as evenly as possible (632 -> 312 + 320, never a
  sliver), runs the four samples per segment, each in its own folder, and
  writes split.json with the position and size of every piece.
- Images are padded to multiples of 8 by default: the missing rows/columns
  are added as white (or --pad-color RRGGBB) on the bottom/right border, never
  inside the art. Use --no-pad to require exact multiples instead.
- Samples are always numbered the same way:
      1 = A fidelity   2 = B worst case   3 = C balance worst   4 = D balance
  The number is the choice; the letter is the recipe.
"""
import argparse
import base64
import glob
import json
import os
import pathlib
import re
import shutil
import sys
import time
import traceback
import zlib

import numpy as np
from PIL import Image, ImageDraw, ImageFont

# A windowed .exe has no console: sys.stdout/stderr are None there, and the
# GUI replaces them with its own log stream, which has no reconfigure().
for _s in (sys.stdout, sys.stderr):
    if _s is not None and hasattr(_s, "reconfigure"):
        try:
            _s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from md_color import MD_GRID_RGB  # noqa: E402
from md_color import rgb_to_lab as true_lab  # noqa: E402

APP_NAME = "VDP Studio"
APP_NAME_BEFORE = "MD Background Tools"   # the folder of older installs


def _user_root():
    """Folder for profile.json, the default res/ folder and error logs.

    A frozen .exe that already has a profile.json beside it keeps using that
    folder (older installs). Otherwise it is Documents/VDP Studio, a place
    every user can write to and find (the .exe may sit in a read-only or
    downloads folder); a Documents/MD Background Tools of an older install is
    renamed to it once (or kept, when it cannot be)."""
    exe_dir = os.path.dirname(os.path.abspath(sys.executable))
    if os.path.exists(os.path.join(exe_dir, "profile.json")):
        return exe_dir
    docs = os.path.join(os.path.expanduser("~"), "Documents")
    base = docs if os.path.isdir(docs) else os.path.expanduser("~")
    path = os.path.join(base, APP_NAME)
    before = os.path.join(base, APP_NAME_BEFORE)
    if not os.path.exists(path) and os.path.isdir(before):
        try:
            os.rename(before, path)
        except OSError:
            return before
    try:
        os.makedirs(path, exist_ok=True)
        return path
    except OSError:
        return exe_dir


if getattr(sys, "frozen", False):
    ROOT = _user_root()
else:
    ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROFILE = os.path.join(ROOT, "profile.json")

LEVELS = np.array([0, 52, 87, 116, 144, 172, 206, 255], dtype=np.float64)

BAYER4 = np.array([[0, 8, 2, 10], [12, 4, 14, 6], [3, 11, 1, 9], [15, 7, 13, 5]])
BAYER8 = np.array([
    [0, 32, 8, 40, 2, 34, 10, 42],
    [48, 16, 56, 24, 50, 18, 58, 26],
    [12, 44, 4, 36, 14, 46, 6, 38],
    [60, 28, 52, 20, 62, 30, 54, 22],
    [3, 35, 11, 43, 1, 33, 9, 41],
    [51, 19, 59, 27, 49, 17, 57, 25],
    [15, 47, 7, 39, 13, 45, 5, 37],
    [63, 31, 55, 23, 61, 29, 53, 21],
])

# 8x8 clustered-dot (halftone) threshold matrix, 45 degree screen: 0..63.
# Two 4x4 cells on the diagonal (top-left, bottom-right) hold the dark dots and
# take the low thresholds; the other diagonal holds the light dots, grown from
# their own centre with the high thresholds. v1 put both low cells in the left
# column, which turned the screen into vertical 4 px stripes.
_CLUSTER4 = np.array([[12, 5, 6, 13],
                      [4, 0, 1, 7],
                      [11, 3, 2, 8],
                      [15, 10, 9, 14]])
HALFTONE8 = np.block([[2 * _CLUSTER4, 63 - 2 * _CLUSTER4],
                      [62 - 2 * _CLUSTER4, 2 * _CLUSTER4 + 1]])
# The 8 px screen above is correct but coarse: on 320 px art it reads as a
# checkerboard. "halftone" uses the same 45 degree layout with a 4 px period.
_CLUSTER2 = np.array([[0, 1], [3, 2]])
HALFTONE4 = np.block([[2 * _CLUSTER2, 15 - 2 * _CLUSTER2],
                      [14 - 2 * _CLUSTER2, 2 * _CLUSTER2 + 1]])

# The MD DAC has 15 steps. Normal colours use the even steps (the 8 LEVELS);
# shadow shows step n and highlight step n + 7 for a 3-bit level n.
DAC15 = np.array([0, 29, 52, 70, 87, 101, 116, 130, 144, 158, 172, 187, 206, 228, 255],
                 dtype=np.float64)

# --------------------------------------------------------------------------
# how the conversion measures a colour (v2.14)
# --------------------------------------------------------------------------
# Every colour comparison of the conversion (the colour of a pixel, the palette
# of a tile, the palettes made, the tile merge and the numbers reported) goes
# through rgb_to_lab() below, so the choices and the measure always agree.
#
# Colour weight (0..1, 1 = plain Lab): the colour axes a*, b* are scaled by the
# weight. Lower, a slightly tinted colour of the right lightness can win over a
# grey of the wrong one. At 0 only the lightness counts. v2.13 weighted only
# the choice of the pixel and still chose the palette of each tile by plain
# Lab: at 0 nothing kept the colour in check and the tile choice then gave up
# the lightness to save colour (an all-green floor on a dark grey cave).
COLOR_WEIGHT = 1.0
# Grey mode: a colour counts only as the grey a monochrome filter shows: the
# MD levels as BlastEm 1.0 outputs them (read from its screenshots), weighted
# by Rec.601 (0.299 R + 0.587 G + 0.114 B). Colours are free: any colour of the
# right grey will do, so the picture only makes sense seen through the filter.
GREY_MODE = False
GREY_DAC15 = np.array([0, 27, 49, 71, 87, 103, 119, 130, 146, 157, 174, 190, 206, 228, 255],
                      dtype=np.float64)
GREY_FORMULA = np.array([0.299, 0.587, 0.114])
_GREY_LUT = np.arange(256, dtype=np.float64)
_GREY_LUT[DAC15.astype(int)] = GREY_DAC15


def grey_value(rgb):
    """The grey (0..255) a monochrome filter shows for each colour. MD output
    values (normal, shadow and highlight steps) become the BlastEm ones; any
    other value (a source pixel) is taken as it is."""
    a = np.asarray(rgb, dtype=np.float64)
    ai = np.clip(np.rint(a), 0, 255).astype(np.int64)
    a = np.where(a == ai, _GREY_LUT[ai], a)
    return a @ GREY_FORMULA


# Test build: the measure of a tiled palette quantizer found online. Plain
# sRGB values weighted 2, 4, 1 (red, green, blue): green, nearly the
# lightness, counts most, yet a shift between red and green still costs a lot
# (Lab with a low colour weight lets a brown roof turn olive). Scaled so that
# near colours lie about as far apart as in Lab, the thresholds of the tool
# keep their size. The weights can be set ("rgb:3-6-1"): only their ratio
# counts (2-4-1 and 4-8-2 are the same measure), and the scale keeps the sum
# of the 2-4-1 weights, so the thresholds stay put. Only the extra columns of
# the test build use it; the numbers in the gallery are always measured the
# usual way.
COLOR_SPACE = "lab"
RGB241_W = np.sqrt(np.array([2.0, 4.0, 1.0]))
RGB241_K = 0.2         # measured: Lab / this measure is 0.19 for near colours, 0.31 overall
RGB_SCALE = RGB241_W * RGB241_K   # per channel, for the weights in use
ONLINE_WEIGHTS = (2.0, 4.0, 1.0)


def parse_rgb_weights(text):
    """'2-4-1' (also 2/4/1, 2:4:1 or 2 4 1) -> (2.0, 4.0, 1.0); every weight > 0."""
    t = str(text).strip().lower()
    if t.startswith("rgb:"):
        t = t[4:]
    for sep in ("/", ":", " ", "x"):
        t = t.replace(sep, "-")
    parts = [q for q in t.split("-") if q != ""]
    try:
        w = tuple(float(q.replace(",", ".")) for q in parts)
    except ValueError:
        w = ()
    if len(w) != 3 or not all(np.isfinite(w)) or min(w) <= 0:
        raise SystemExit(f"RGB weights {text!r}: give three numbers above 0, red-green-blue, "
                         f"as 2-4-1")
    return w


def rgb_weights_text(w):
    return "-".join(f"{float(v):g}" for v in w)


def measure_name(space):
    """The one spelling of a colour measure: 'lab' or 'rgb:R-G-B'."""
    space = (space or "lab").strip().lower()
    if space == "lab":
        return "lab"
    if space == "rgb241":
        return "rgb:" + rgb_weights_text(ONLINE_WEIGHTS)
    return "rgb:" + rgb_weights_text(parse_rgb_weights(space))


def set_color_space(space):
    """"lab" (the tool), "rgb:R-G-B" (sRGB with these weights) or "rgb241"
    (rgb:2-4-1)."""
    global COLOR_SPACE, RGB_SCALE
    space = measure_name(space)
    if space != COLOR_SPACE:
        if space != "lab":
            w = np.array(parse_rgb_weights(space))
            # w * (7 / sum): exactly the 2-4-1 scale for 2-4-1 itself
            RGB_SCALE = np.sqrt(w * (sum(ONLINE_WEIGHTS) / w.sum())) * RGB241_K
        COLOR_SPACE = space
        _measure_changed()
    return COLOR_SPACE


def color_space():
    return COLOR_SPACE


def rgb_to_lab(rgb):
    """Lab as the conversion measures it (see above)."""
    if GREY_MODE:
        y = grey_value(rgb)
        lab = true_lab(np.stack([y, y, y], axis=-1))
        lab[..., 1:] = 0.0
        return lab
    if COLOR_SPACE != "lab":
        return np.asarray(rgb, np.float64) * RGB_SCALE
    lab = true_lab(rgb)
    if COLOR_WEIGHT != 1.0:
        lab[..., 1:] *= COLOR_WEIGHT
    return lab


MD_GRID_LAB = rgb_to_lab(MD_GRID_RGB)


def _measure_changed():
    global MD_GRID_LAB
    MD_GRID_LAB = rgb_to_lab(MD_GRID_RGB)


def set_color_weight(w):
    """Colour weight of the conversion, 0..1 (1 = normal)."""
    global COLOR_WEIGHT
    w = 1.0 if w is None else float(w)
    if not 0.0 <= w <= 1.0:
        raise SystemExit(f"colour weight {w}: use a value from 0 to 1 (1 = normal)")
    COLOR_WEIGHT = w
    _measure_changed()
    return w


def color_weight():
    return COLOR_WEIGHT


def set_grey_mode(on):
    """Grey mode on or off (see above)."""
    global GREY_MODE
    if isinstance(on, str):
        t = on.strip().lower()
        if t in ("on", "yes", "1", "true", "grey", "gray"):
            on = True
        elif t in ("off", "no", "0", "false", "none", ""):
            on = False
        else:
            raise SystemExit(f"grey mode {on!r}: use on or off")
    GREY_MODE = bool(on)
    _measure_changed()
    return GREY_MODE


def grey_mode():
    return GREY_MODE


# v2.16: preference between dots and solid colour, 0..1 (0.5 = normal, the
# strength presets as they are). Above 0.5 a dither must win by more before it
# draws dots; below, it dithers more readily. It scales, for every dither:
#   ordered4/8, halftone, bluenoise: the grain cost and the dE under which a
#     solid colour is kept without trying a mix (DITHER_STRENGTHS floor);
#   ordered2: the margin the checker must win by (CHECKER_MARGIN), +-SOLID_SPAN;
#   diffusions: how much of the error is spread (_diffusion_strength).
# The error each pixel is left with follows it, so the palette of each tile is
# chosen by the same preference.
SOLID_PREF = 0.5
SOLID_RANGE = 4.0     # factor on the grain cost at 0 (1/4) and at 1 (x4)
SOLID_SPAN = 4.0      # dE added to the ordered2 margin from 0 to 1 (-2..+2)


def set_solid_pref(p):
    """Dots vs solid colour preference, 0..1 (0.5 = normal)."""
    global SOLID_PREF
    p = 0.5 if p is None else float(p)
    if not 0.0 <= p <= 1.0:
        raise SystemExit(f"solid preference {p}: use a value from 0 to 1 (0.5 = normal)")
    SOLID_PREF = p
    return p


def solid_pref():
    return SOLID_PREF


def _solid_factor():
    """1 at the normal preference, 1/SOLID_RANGE at 0, SOLID_RANGE at 1."""
    return SOLID_RANGE ** ((SOLID_PREF - 0.5) * 2.0)

try:  # optional: numba makes the error diffusion loops ~50x faster
    from numba import njit as _njit
except Exception:  # pragma: no cover - plain Python fallback
    def _njit(*a, **k):
        if a and callable(a[0]):
            return a[0]
        return lambda f: f


def _blue_noise_matrix(n=16, sigma=1.5):
    """Deterministic blue-noise threshold matrix (16x16 by default).

    Greedy void filling with a Gaussian inhibition kernel: each new rank goes
    to the emptiest cell, so the dots stay spread out in the frequency domain.
    """
    radius = max(1, int(3 * sigma))
    yy, xx = np.mgrid[-radius:radius + 1, -radius:radius + 1]
    kern = np.exp(-(xx * xx + yy * yy) / (2.0 * sigma * sigma))
    kern /= kern.sum()
    rng = np.random.default_rng(0x5EED)
    tie = rng.random((n, n)) * 1e-9
    density = np.zeros((n, n), np.float64)
    used = np.zeros((n, n), bool)
    rank = np.full((n, n), -1, np.int32)
    for k in range(n * n):
        score = density + tie
        score[used] = np.inf
        y, x = divmod(int(np.argmin(score)), n)
        rank[y, x] = k
        used[y, x] = True
        for dy in range(-radius, radius + 1):
            for dx in range(-radius, radius + 1):
                density[(y + dy) % n, (x + dx) % n] += kern[dy + radius, dx + radius]
    return rank


BLUE16 = _blue_noise_matrix(16)

MODES = ("normal", "shadow", "highlight", "both")
DITHERS = ("none", "ordered2", "ordered4", "ordered8", "floyd", "atkinson", "stucki",
           "halftone", "bluenoise", "riemersma",
           "diagonal4", "horizontal4", "vertical4", "diagonal2", "horizontal2", "vertical2")
# ordered2: Bayer 2x2 held at 50% - see _checker_mix. N colours give 2N-1 tones.
# diagonal/horizontal/vertical 2 and 4: pattern dithers - see _pattern_mix.

# Fixed slot order: the number never moves, the letter is the recipe.
LETTERS = "ABCD"


# --------------------------------------------------------------------------
# color
# --------------------------------------------------------------------------
def lab_to_rgb(lab):
    """RGB of a Lab point given in the measure of rgb_to_lab()."""
    lab = np.asarray(lab, dtype=np.float64)
    if COLOR_SPACE != "lab" and not GREY_MODE:
        return np.clip(lab / RGB_SCALE + 0.5, 0, 255).astype(np.uint8)
    L, a, b = lab[..., 0], lab[..., 1], lab[..., 2]
    if GREY_MODE or COLOR_WEIGHT == 0.0:
        a, b = np.zeros_like(a), np.zeros_like(b)
    elif COLOR_WEIGHT != 1.0:
        a, b = a / COLOR_WEIGHT, b / COLOR_WEIGHT
    fy = (L + 16.0) / 116.0
    fx = fy + a / 500.0
    fz = fy - b / 200.0

    def inv(f):
        return np.where(f ** 3 > 216.0 / 24389.0, f ** 3, (116.0 * f - 16.0) * 27.0 / 24389.0)

    xyz = np.stack([inv(fx), inv(fy), inv(fz)], axis=-1) * np.array([0.95047, 1.0, 1.08883])
    m = np.array([[3.2404542, -1.5371385, -0.4985314],
                  [-0.9692660, 1.8760108, 0.0415560],
                  [0.0556434, -0.2040259, 1.0572252]])
    lin = xyz @ m.T
    c = np.where(lin > 0.0031308, 1.055 * np.maximum(lin, 0.0) ** (1 / 2.4) - 0.055, 12.92 * lin)
    return np.clip(c * 255.0 + 0.5, 0, 255).astype(np.uint8)


def snap_md(rgb):
    """Snap every color to the 512-color MD grid (nearest in Lab).

    Done in chunks: the direct version builds an (N, 512, 3) float matrix, which
    is gigabytes on a full image and dies with MemoryError around one megapixel
    - and it dies before anything is written to disk.
    """
    rgb = np.asarray(rgb, dtype=np.float64)
    shape = rgb.shape[:-1]
    lab = rgb_to_lab(rgb).reshape(-1, 3)
    out = np.empty((lab.shape[0], 3), np.uint8)
    passo = 16384
    for i in range(0, lab.shape[0], passo):
        d = dists(lab[i:i + passo], MD_GRID_LAB)
        out[i:i + passo] = MD_GRID_RGB[d.argmin(1)]
    return out.reshape(shape + (3,))


def dists(pts, cent):
    """Squared Lab distance, without blowing memory ((n,3) x (k,3) -> (n,k))."""
    pts = np.asarray(pts, dtype=np.float64)
    cent = np.asarray(cent, dtype=np.float64)
    return np.maximum((pts * pts).sum(1)[:, None] + (cent * cent).sum(1)[None, :] - 2.0 * pts @ cent.T, 0.0)


def luma(rgb):
    return 0.299 * rgb[..., 0] + 0.587 * rgb[..., 1] + 0.114 * rgb[..., 2]


def has_alpha(path):
    im = Image.open(path)
    return im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info)


def transparent_fraction(path):
    """Fraction of fully transparent pixels; 0 for an opaque image."""
    im = Image.open(path)
    if not has_alpha(path):
        return 0.0
    a = np.asarray(im.convert("RGBA"))[..., 3]
    return float((a == 0).mean())


def load(path, bg=None):
    """RGB pixels. An alpha channel is composited on bg (default white), never
    dropped: PIL would turn every transparent pixel into black."""
    bg = PAD_FILL if bg is None else bg
    im = Image.open(path)
    if has_alpha(path):
        rgba = im.convert("RGBA")
        base = Image.new("RGB", rgba.size, tuple(int(v) for v in bg))
        base.paste(rgba, (0, 0), rgba)
        return np.asarray(base, dtype=np.uint8)
    return np.asarray(im.convert("RGB"), dtype=np.uint8)


PAD_FILL = (255, 255, 255)


def parse_fill(text):
    """Border color for the padding: RRGGBB (the # is optional)."""
    if not text:
        return PAD_FILL
    t = text.strip().lstrip("#")
    if len(t) == 6:
        return tuple(int(t[i:i + 2], 16) for i in (0, 2, 4))
    raise SystemExit(f"pad color must be RRGGBB: {text}")


RESIZE_W, RESIZE_H = 320, 224
PLANE_MAX = 512          # the biggest plane is 64x64 tiles = 512x512 px


# v2.12: the resize method is a choice. nearest is the default on purpose: it
# never invents a colour and never blurs the pixels the palette will have to
# carry. The others mix neighbours (smoother when shrinking a photo or a
# painting, but they add in-between colours the palette has to absorb).
RESIZE_METHODS = ("nearest", "bilinear", "bicubic", "lanczos", "area")
_PIL_RESIZE = {"nearest": Image.NEAREST, "bilinear": Image.BILINEAR,
               "bicubic": Image.BICUBIC, "lanczos": Image.LANCZOS, "area": Image.BOX}
RESIZE_MAX = 4096


def parse_resize(how):
    """(width, height) the image should have, or None for no resize.

    'width' = 320 wide and 'height' = 224 tall (the old answers). 'WxH' sets
    both sides (the aspect ratio is NOT kept); 'Wx' or 'xH' sets one side and
    the other follows the aspect ratio. A side left out is None.
    """
    t = str(how or "none").strip().lower().replace(" ", "").replace("*", "x")
    if t in ("", "none", "no", "n", "0x0", "x"):
        return None
    if t == "width":
        return (RESIZE_W, None)
    if t == "height":
        return (None, RESIZE_H)
    m = re.fullmatch(r"(\d*)x(\d*)", t)
    if not m:
        raise SystemExit(f"unknown resize: {how} (use width, height, none, "
                         "400x (width 400), x300 (height 300) or 400x300)")
    w, h = (int(v) if v and int(v) else None for v in m.groups())
    if w is None and h is None:
        return None
    for v in (w, h):
        if v is not None and not 8 <= v <= RESIZE_MAX:
            raise SystemExit(f"resize: each side from 8 to {RESIZE_MAX} px ({how})")
    return (w, h)


def resize_text(how):
    """The answer written back, in the 'Wx' / 'xH' / 'WxH' / 'none' form."""
    t = parse_resize(how)
    if t is None:
        return "none"
    return f"{t[0] or ''}x{t[1] or ''}"


def resize_size(w, h, how):
    """The (width, height) the image will have after resize_to."""
    t = parse_resize(how)
    if t is None:
        return w, h
    tw, th = t
    if tw and th:
        return tw, th
    if tw:
        return tw, max(1, int(round(h * tw / w)))
    return max(1, int(round(w * th / h))), th


def resize_method(name):
    m = str(name or "nearest").strip().lower()
    if m not in _PIL_RESIZE:
        raise SystemExit(f"unknown resize method: {name} ({', '.join(RESIZE_METHODS)})")
    return m


def resize_to(rgb, how, method="nearest"):
    """Resize the picture: see parse_resize for 'how', RESIZE_METHODS for the
    method (nearest by default, the only one that adds no colour)."""
    h, w = rgb.shape[:2]
    nw, nh = resize_size(w, h, how)
    if (nw, nh) == (w, h):
        return rgb
    return np.asarray(Image.fromarray(rgb).resize((nw, nh), _PIL_RESIZE[resize_method(method)]),
                      np.uint8)


def pad8(rgb, fill=PAD_FILL):
    """Grow the image to multiples of 8, always at the bottom/right edge.

    A plane is made of 8x8 tiles, so a side that is not a multiple of 8 cannot
    be tiled. Nothing is inserted inside the image: the missing rows/columns go
    on the border, so every original pixel keeps its (x, y).
    """
    h, w = rgb.shape[:2]
    ph, pw = (-h) % 8, (-w) % 8
    if not ph and not pw:
        return rgb, (0, 0)
    out = np.empty((h + ph, w + pw, 3), np.uint8)
    out[:, :] = np.asarray(fill, np.uint8)
    out[:h, :w] = rgb
    return out, (pw, ph)


def auto_gain(rgb):
    """Gain so the art fits the usable MD grid range (the capture is very dark)."""
    l = luma(rgb.astype(np.float64))
    p = float(np.percentile(l, 99.5))
    if p < 1:
        return 1.0
    return float(np.clip(230.0 / p, 1.0, 2.6))


def parse_gain(text, rgb):
    """Brightness gain from text: auto (measured on rgb), none (1.0) or a number."""
    g = str(text if text is not None else "auto").strip().lower()
    if g == "auto":
        return auto_gain(rgb)
    if g in ("none", "off", "no", ""):
        return 1.0
    try:
        v = float(g.replace(",", "."))
    except ValueError:
        raise SystemExit(f"gain: auto, none or a number, not {text!r}")
    if not 0.1 <= v <= 4.0:
        raise SystemExit(f"gain {v}: use a number between 0.1 and 4")
    return v


def prepare(rgb, gain, brightness=0.0):
    if gain == 1.0 and brightness == 0.0:
        return rgb
    return np.clip(rgb.astype(np.float64) * gain + brightness, 0, 255).astype(np.uint8)


def file_uri(path):
    """file:///... — clickable in the terminal and in the browser."""
    return pathlib.Path(path).resolve().as_uri()


def show_link(label, path):
    """Print the file as a link: OSC 8 in a terminal; file:// always."""
    u = file_uri(path)
    name = os.path.basename(path)
    if sys.stdout is not None and getattr(sys.stdout, "isatty", lambda: False)():
        print(f"{label}: \033]8;;{u}\033\\{name}\033]8;;\033\\")
    else:
        print(f"{label}: {name}")
    print(f"  link: {u}")


def make_unique_dir(path):
    """Create path, or the first free path_2, path_3... if it already exists.

    A run must never overwrite a previous result and must not fail just because
    the folder is already there. Explicit "." (or the current directory) is
    respected as-is: that is the documented "drop the files here" choice.
    """
    path = os.path.normpath(path)
    if not os.path.exists(path):
        try:
            os.makedirs(path)
            return path
        except FileExistsError:
            pass
    parent, name = os.path.split(path)
    n = 2
    while True:
        cand = os.path.join(parent, f"{name}_{n}")
        if not os.path.exists(cand):
            try:
                os.makedirs(cand)
                print(f"folder already exists: using {cand}")
                return cand
            except FileExistsError:
                pass
        n += 1


def write_open_page(folder, title, items):
    """Local page: opens the comparison and the four samples with one click."""
    lines = ["<!doctype html>", '<meta charset="utf-8">', f"<title>{title}</title>",
             '<body style="margin:0;background:#16161a;color:#e8e8e8;'
             'font:14px/1.4 Segoe UI,sans-serif">',
             f'<h2 style="margin:0;padding:14px 14px 6px">{title}</h2>',
             '<p style="margin:0;padding:0 14px 12px">']
    for i, (name, label) in enumerate(items):
        sep = "" if i == len(items) - 1 else " · "
        lines.append(f'<a style="color:#8cf" href="{name}">{label}</a>{sep}')
    lines.append("</p>")
    lines.append(f'<img src="{items[0][0]}" style="max-width:100%;display:block">')
    lines.append("</body>")
    path = os.path.join(folder, "open.html")
    open(path, "w", encoding="utf-8", newline="\n").write("\n".join(lines) + "\n")
    return path


# --------------------------------------------------------------------------
# palette
# --------------------------------------------------------------------------
def _pp(pts, w, k, rnd):
    n = len(pts)
    p = np.asarray(w, np.float64)
    s = p.sum()
    p = np.full(n, 1.0 / n) if not np.isfinite(s) or s <= 0 else p / s
    c = [pts[int(rnd.choice(n, p=p))]]
    d2 = ((pts - c[0]) ** 2).sum(1)
    for _ in range(1, k):
        pp = d2 / (d2.sum() + 1e-12)
        pp = np.nan_to_num(pp, nan=0.0, posinf=0.0, neginf=0.0)
        s = pp.sum()
        pp = np.full(n, 1.0 / n) if s <= 0 else pp / s
        i = int(rnd.choice(n, p=pp))
        c.append(pts[i])
        d2 = np.minimum(d2, ((pts - pts[i]) ** 2).sum(1))
    return np.array(c)


def _dedupe(cent, pts, w):
    seen = {}
    for j in range(len(cent)):
        key = tuple(np.round(cent[j], 2))
        if key in seen:
            d = dists(pts, cent).min(1) * w
            cent[j] = pts[int(d.argmax())]
        seen[key] = j
    return cent


def kmeans_md(lab, k, weights=None, seed=0, iterations=12, sample=40000):
    """k-means in Lab with the codebook restricted to the MD grid."""
    rnd = np.random.default_rng(seed)
    pts = np.asarray(lab, dtype=np.float64).reshape(-1, 3)
    k = max(1, min(k, len(np.unique(np.round(pts, 2), axis=0))))
    w = np.ones(len(pts)) if weights is None else np.maximum(np.asarray(weights, np.float64).reshape(-1), 1e-6)
    if len(pts) > sample:
        p = w / w.sum()
        ii = rnd.choice(len(pts), sample, replace=False, p=p)
        sub, wsub = pts[ii], w[ii]
    else:
        sub, wsub = pts, w
    cent = _pp(sub, wsub, k, rnd)
    for _ in range(iterations):
        d = dists(pts, cent)
        idx = d.argmin(1)
        new = cent.copy()
        worst = pts[int(d.min(1).argmax())]
        for j in range(k):
            m = idx == j
            new[j] = np.average(pts[m], axis=0, weights=w[m]) if m.any() else worst
        new = rgb_to_lab(snap_md(lab_to_rgb(new)))
        new = _dedupe(new, pts, w)
        if np.abs(new - cent).max() < 0.4:
            cent = new
            break
        cent = new
    idx = dists(pts, cent).argmin(1)
    pal = snap_md(lab_to_rgb(cent))
    return pal, idx.reshape(np.asarray(lab).shape[:-1])


def refine_palette(lab_flat, pal, k, weights=None, seed=0, sample=6000):
    """Guarantee k distinct grid colors: fill with the color that cuts error the most."""
    rnd = np.random.default_rng(seed)
    pts = np.asarray(lab_flat, np.float64).reshape(-1, 3)
    if len(pts) > sample:
        sub = pts[rnd.choice(len(pts), sample, replace=False)]
    else:
        sub = pts
    current = np.unique(np.asarray(pal, np.uint8), axis=0)
    if len(current) >= k:
        return current[:k]
    used = {tuple(int(v) for v in c) for c in current}
    cand = np.array([c for c in MD_GRID_RGB.astype(np.uint8) if tuple(int(v) for v in c) not in used])
    if not len(cand):
        return current
    d = dists(sub, rgb_to_lab(current)).min(1)
    while len(current) < k and len(cand):
        dc = dists(sub, rgb_to_lab(cand))
        new = np.minimum(d[:, None], dc)
        j = int((d[:, None] - new).sum(0).argmax())
        current = np.vstack([current, cand[j:j + 1]])
        d = new[:, j]
        cand = np.delete(cand, j, axis=0)
    return current


def border_key(rgb, border=2):
    """Border color: with transparency those pixels become index 0 (hole)."""
    h, w = rgb.shape[:2]
    px = np.concatenate([rgb[:border].reshape(-1, 3), rgb[-border:].reshape(-1, 3),
                         rgb[:, :border].reshape(-1, 3), rgb[:, -border:].reshape(-1, 3)])
    colors, count = np.unique(px, axis=0, return_counts=True)
    return colors[int(count.argmax())]


KEY_TOLERANCE = 3.0   # dE around the border colour that still counts as backdrop


def key_mask(rgb, key, tol=KEY_TOLERANCE):
    """Pixels that are the backdrop: the key colour, give or take tol (Lab dE)."""
    key = np.asarray(key, np.float64).reshape(1, 3)
    exact = np.all(rgb == key.astype(np.uint8), axis=2)
    if tol <= 0:
        return exact
    d = np.sqrt(dists(true_lab(rgb.reshape(-1, 3).astype(np.float64)),
                      true_lab(key))[:, 0]).reshape(rgb.shape[:2])
    return exact | (d <= tol)


def backdrop_mask(rgb, resp):
    """Backdrop pixels of the SOURCE, matched against the colour found on the
    border (key_src), not against its MD-grid snap. v1 compared with the snapped
    colour, so a 250,250,250 border (snapped to 255) marked no pixel at all.
    With key_holes False (the border is part of the art) there are no holes."""
    if resp.get("key_holes") is False:
        return np.zeros(rgb.shape[:2], bool)
    src = resp.get("key_src")
    return key_mask(rgb, src if src is not None else resp["key"])


KEY_BORDER_MIN = 0.85   # share of the border that must be the key colour


def backdrop_is_real(rgb, key_src, path=None):
    """Is the border colour a real backdrop, or just the edge of the art?

    v2.5 always turned the border colour into holes (index 0). On a picture
    whose edge is a sky or a gradient, the most common border colour is only
    one tone of it, and every pixel near that tone became a flat backdrop
    hole (and, with shadow, a dark block). A real backdrop is either
    transparency in the file or a border that is (almost) all one colour.
    Returns (real, share of the border that matches, reason).
    """
    if path is not None:
        try:
            if transparent_fraction(path) > 0.001:
                return True, 1.0, "transparent pixels in the file"
        except Exception:
            pass
    b = 2
    px = np.concatenate([rgb[:b].reshape(-1, 3), rgb[-b:].reshape(-1, 3),
                         rgb[:, :b].reshape(-1, 3), rgb[:, -b:].reshape(-1, 3)])
    share = float(key_mask(px.reshape(-1, 1, 3), key_src).mean())
    if share >= KEY_BORDER_MIN:
        return True, share, f"{share:.0%} of the border is that colour"
    return False, share, (f"only {share:.0%} of the border is that colour: the "
                          "border is part of the art")


def order_palette(pal, idx):
    """Most used color at index 0 (the backdrop), the rest by luma."""
    count = np.bincount(idx.reshape(-1), minlength=len(pal))
    first = int(count.argmax())
    rest = [i for i in range(len(pal)) if i != first]
    order_luma = luma(np.asarray(pal, np.float64))
    rest.sort(key=lambda i: order_luma[i])
    order = [first] + rest
    remap = np.zeros(len(pal), np.uint8)
    for new, old in enumerate(order):
        remap[old] = new
    return np.asarray(pal, np.uint8)[order], remap[idx]


def arrange15(pal, idx):
    """No index 0 in the art: sort the 15 by luma."""
    order = np.argsort(luma(np.asarray(pal, np.float64)))
    remap = np.zeros(len(pal), np.uint8)
    remap[order] = np.arange(len(pal))
    return np.asarray(pal, np.uint8)[order], remap[idx]


def _nivel(c):
    """Which of the 8 MD levels a channel value is (0..7)."""
    return int(np.abs(LEVELS - float(c)).argmin())


def _do_nivel(n):
    return int(LEVELS[int(np.clip(n, 0, 7))])


def shadow_palette(pal):
    """What the VDP shows on a LOW priority tile: half brightness.

    Shadow is not a palette: it is the shadow/highlight circuit darkening the
    pixels of the tile that has priority 0. The DAC has 15 steps and a normal
    3-bit level n sits on step 2n; shadow shows step n. These colours are OFF
    the normal 8-level grid (v1 snapped them back onto it, e.g. level 7 gave
    116 instead of 130).
    """
    lv = np.vectorize(_nivel)(np.asarray(pal, int))
    return DAC15[lv].round().astype(np.uint8)


def highlight_palette(pal):
    """What a highlight pixel shows: DAC step n + 7 (halfway to white).

    Highlight is not a tile attribute: on hardware it needs a sprite pixel of
    PAL3 index 14 over the area. This table only measures what it would look
    like, so the tool can say where it would pay off. (v1 used n + n/2 on the
    normal grid: level 4 gave 206 instead of 187.)
    """
    lv = np.vectorize(_nivel)(np.asarray(pal, int))
    return DAC15[lv + 7].round().astype(np.uint8)


def variants(pal, mode):
    """Deprecated: shadow/highlight are not spare palettes, they are VDP effects.

    Kept so old profiles/samples keep loading; new code uses shadow_palette()
    and highlight_palette().
    """
    out = {"normal": np.asarray(pal, np.uint8)}
    if mode in ("shadow", "both"):
        out["shadow"] = shadow_palette(pal)
    if mode in ("highlight", "both"):
        out["highlight"] = highlight_palette(pal)
    return out


def mode_variants(mode):
    return {"normal": ["normal"], "shadow": ["shadow"], "highlight": ["highlight"],
            "both": ["normal", "shadow", "highlight"]}[mode]


# --------------------------------------------------------------------------
# shadow-aware planning (v2.4)
# --------------------------------------------------------------------------
# With shadow on, every palette p has a free second version: the same 16 CRAM
# slots shown at half brightness on a low priority tile. v2.3 and earlier chose
# the 15 colours, dithered and reduced as if shadow did not exist, and only at
# the end let each finished tile try the darker version. Now the darker version
# is a real option from the start: a tile picks one of 2n "effective" palettes
# (p normal or p shadowed), the dither runs inside that choice, the reduction
# compares tiles as they will be shown, and each palette is re-fitted to the
# pixels of its normal tiles plus the UN-shadowed pixels of its shadow tiles, so
# the 15 colours can leave the darks to the shadow.
# Effective tile_pal: 0..n-1 normal, n..2n-1 shadowed (real palette = tp % n).

def shadow_on(resp):
    """Shadow chosen together with the palettes (mode shadow or both)."""
    return (resp.get("mode") in ("shadow", "both")
            and not resp.get("shadow_late"))


def eff_pals(pals, resp):
    """The palettes a tile may pick: n normal, plus their shadow if planned."""
    base = [np.asarray(p, np.uint8) for p in pals]
    if shadow_on(resp):
        return base + [shadow_palette(p) for p in base]
    return base


def split_tile_pal(tile_pal, n):
    """Effective tile_pal -> (real palette 0..n-1, shadow mask or None)."""
    tp = np.asarray(tile_pal)
    if tp.size and int(tp.max()) >= n:
        return (tp % n).astype(np.uint8), tp >= n
    return tp.astype(np.uint8), None


def unshadow(rgb):
    """Normal-grid colour that the VDP would show as this colour when shadowed.

    Shadow shows DAC step n for level n (0..130); this inverts it, continuous,
    so the palette k-means can fit the colour the CRAM must hold. Values above
    the brightest shadow step (130) cannot be reached and stay at level 7.
    """
    x = np.interp(np.asarray(rgb, np.float64), DAC15[:8], np.arange(8.0))
    return np.interp(x, np.arange(8.0), LEVELS.astype(np.float64))


def shadow_equivalent(rgb, shadow_tiles):
    """The image with the pixels of shadow tiles replaced by unshadow()."""
    out = np.asarray(rgb, np.float64).copy()
    if shadow_tiles is not None and np.any(shadow_tiles):
        sel = np.repeat(np.repeat(np.asarray(shadow_tiles, bool), 8, 0), 8, 1)
        out[sel] = unshadow(out[sel])
    return out


SHADOW_SEED_MAX = 135   # a tile whose bright pixels fit the shadow range


def shadow_seed_tiles(rgb):
    """Tiles that can be drawn entirely in shadow: 95% of their channel
    values at or below the brightest shadow step. Seeds the first palettes."""
    h, w = rgb.shape[:2]
    nh, nw = h // 8, w // 8
    mx = np.asarray(rgb[:nh * 8, :nw * 8], np.float64).max(2)
    q = np.quantile(mx.reshape(nh, 8, nw, 8).transpose(0, 2, 1, 3).reshape(nh, nw, 64),
                    0.95, axis=2)
    return q <= SHADOW_SEED_MAX


# --------------------------------------------------------------------------
# painting (indices) and dithering
# --------------------------------------------------------------------------
SPECK_FLOOR = 0.10    # below this a pair is specks, not a tone
MIX_CEILING = 0.45    # ... and above this even a far pair blends
DITHER_FLOOR = 6.0    # dE a solid color may cost before a mix is worth it
FEW_PAIRS = 10        # candidate pairs tried per pixel before falling back

# Dither strength is a percentage, 0 to 100. 0 = no dots (each pixel takes
# the nearest colour); 25, 50 and 75 are the old presets clean, balanced and
# full, exactly; 100 goes further than full. Every setting of every dither is
# interpolated between those marks (see the curves next to each dither). The
# names still read, so old settings, sweeps and region files keep working.
DITHER_PRESETS = {"clean": 25.0, "balanced": 50.0, "full": 75.0}
DITHER_STRENGTHS = DITHER_PRESETS      # the old name of the presets
DITHER_DEFAULT = "50"
STRENGTH_MARKS = (25.0, 50.0, 75.0, 100.0)


def strength_pct(s):
    """A dither strength (a percentage, or clean/balanced/full) as 0..100."""
    if s is None:
        return DITHER_PRESETS["balanced"]
    if isinstance(s, (int, float, np.integer, np.floating)):
        v = float(s)
    else:
        t = str(s).strip().lower().rstrip("%").strip()
        if t in DITHER_PRESETS:
            return DITHER_PRESETS[t]
        try:
            v = float(t.replace(",", "."))
        except ValueError:
            v = float("nan")
    if not np.isfinite(v) or not 0.0 <= v <= 100.0:
        raise SystemExit(f"dither strength {s!r}: give a percentage from 0 (no dots) to "
                         f"100 (50 = medium)")
    return v


def strength_text(s):
    """The one spelling of a strength: '50', '62.5'."""
    return f"{strength_pct(s):g}"


def parse_strengths(text, name="--dither-strength"):
    """'25, 50, 75' (or clean,balanced,full) -> ['25', '50', '75']."""
    vals = [v.strip() for v in str(text if text is not None else "").replace(";", ",").split(",")
            if v.strip()]
    if not vals:
        raise SystemExit(f"{name}: empty list (give percentages from 0 to 100, as 25, 50, 75)")
    out = []
    for v in vals:
        t = strength_text(v)
        if t not in out:
            out.append(t)
    return out


def _curve(strength, marks, at=STRENGTH_MARKS):
    """A setting at this strength, straight lines between the marks."""
    return float(np.interp(strength_pct(strength), at, marks))


# How fast the required coverage grows with the pair distance. Two colors far
# apart need both well represented to read as a tone; two close ones blend even
# at 10%. The old "full" (75%) keeps the flat floor and squeezes out every bit
# of colour, "clean" (25%) asks for more coverage and leaves flat areas clean.
# Below 25% the floor and the grain cost grow until 0% draws no dots; above
# 75% they shrink and lone specks are allowed (one dot in 16 at 100%).
ORDERED_SEP_INV = (0.0, 1.0 / 130.0, 0.0, 0.0)   # 1/distance where coverage tops out
ORDERED_FLOOR = (10.0, 8.0, DITHER_FLOOR, 4.0)   # dE a solid colour may cost first
SPECK_FLOOR_100 = 1.0 / 16.0                      # the speck floor at 100%

# v2.15: weight of the grain of an ordered pattern against its mix error
# (ordered4/8, halftone, bluenoise). 0 is the v2.14 behaviour; 1 would never
# dither (the grain plus the mix error is the mean error of the pixels, never
# below the solid colour). Tested on a city background: 0.15.
GRAIN_COST = 0.15
GRAIN_STRENGTH = (2.0, 1.0, 0.6, 0.3)    # at 25, 50, 75, 100%

# v2.16: the ordered dithers mix only NEIGHBOUR colours (Gabriel graph: no
# other palette colour inside the sphere whose diameter is the pair). A pair
# that skips over a colour in between (black and olive with a grey between
# them, the dark sky inside a yellow moon) makes salt and pepper; the colour in
# between and one of the two always land closer with less grain.
ORDERED_NEIGHBOURS = True
# v2.16: where the source is smooth (3x3 spread below this, dE) the target of
# the ordered dithers is its 3x3 mean, so the brush texture of a painting does
# not make the mix ratio jump from pixel to pixel and break the pattern into
# noise. Edges and detail (spread above it) keep their own pixels. 0 = off.
ORDERED_SMOOTH = 6.0


def _ordered_mix(lab, lab_pal, shape, n, strength=DITHER_DEFAULT, matrix=None):
    """Ordered dither: per pixel, the PAIR whose mix lands closest to the target.

    The two nearest colors are not always the best mix. A light skin tone sits
    outside the MD grid: the nearest color is a greenish grey, but a warm tone
    and a grey mixed 2:1 land much closer while both stay far on their own. So
    the pair is chosen by the distance from the target to the segment between
    the two colors, and the ordered pattern turns the mix ratio into dots.
    Because the segment includes its ends, a pair is never worse than the
    single nearest color, which is the pair with ratio 0.

    A mix is only used when both colors cover enough of the cell. The eye reads
    a tone when the two are well represented, and reads specks when one of them
    is a few percent - the further apart they are, the sooner it looks like
    dirt. SPECK_FLOOR is the absolute minimum and the preset raises it with the
    pair distance. When no pair qualifies, the solid nearest color wins.

    v2.15: the pair is chosen by its mix error PLUS the grain it makes. Up to
    v2.14 only the mix error counted, so on "full" a dark navy with 10-25% of
    light tan dots won on a dark purple road (the mean was right) and the whole
    image got a yellow drizzle (perceived error 17 against 5 now). The grain
    of a pattern is t(1-t)|a-b|^2, the spread of its pixels around the mix;
    GRAIN_COST weighs it, and a pair that costs more than the solid colour
    loses to it.

    v2.16: only neighbour colours pair up (ORDERED_NEIGHBOURS), and the
    target is the 3x3 mean where the source is smooth (ORDERED_SMOOTH), so
    the pattern stays whole instead of turning into noise.
    """
    pct = strength_pct(strength)
    low = max(min(1.0, pct / 25.0), 1e-9)   # below 25%: on the way to no dots
    sep_inv = _curve(pct, ORDERED_SEP_INV)
    sep_ref = None if sep_inv <= 0 else 1.0 / sep_inv
    speck = float(np.interp(pct, (75.0, 100.0), (SPECK_FLOOR, SPECK_FLOOR_100)))
    sf = _solid_factor()                 # v2.16: dots vs solid (see SOLID_PREF)
    grain = GRAIN_COST * (_curve(pct, GRAIN_STRENGTH) / low) * sf
    floor = (_curve(pct, ORDERED_FLOOR) / low) * np.sqrt(sf)
    lab_pal = np.asarray(lab_pal, np.float64)
    k = len(lab_pal)
    ii, jj = np.triu_indices(k, 1)
    if ORDERED_NEIGHBOURS and len(ii):
        # v2.16: only pairs with no other colour of the palette between them
        mid = (lab_pal[ii] + lab_pal[jj]) / 2.0
        r2 = ((lab_pal[ii] - lab_pal[jj]) ** 2).sum(1) / 4.0
        dm = ((mid[:, None, :] - lab_pal[None, :, :]) ** 2).sum(2)
        ar = np.arange(len(ii))
        dm[ar, ii] = np.inf
        dm[ar, jj] = np.inf
        near = dm.min(1) > r2
        ii, jj = ii[near], jj[near]
    if ORDERED_SMOOTH > 0 and lab.shape[0] == shape[0] * shape[1] > 1:
        # v2.16: smooth target where the source is smooth (see ORDERED_SMOOTH)
        img = np.asarray(lab, np.float64).reshape(shape[0], shape[1], 3)
        mean = _box3(img)
        spread = np.sqrt(np.maximum(_box3(img * img) - mean * mean, 0.0).sum(2))
        lab = np.where((spread < ORDERED_SMOOTH)[..., None], mean, img).reshape(-1, 3)
    u = lab_pal[ii] - lab_pal[jj]
    b = lab_pal[jj]
    uu = (u * u).sum(1)
    keep = uu > 1e-9
    ii, jj, u, b, uu = ii[keep], jj[keep], u[keep], b[keep], uu[keep]
    if sep_ref is None:
        need = np.full(len(ii), speck)
    else:
        need = np.clip(np.sqrt(uu) / sep_ref, speck, MIX_CEILING)
    bb = (b * b).sum(1)
    bu = (b * u).sum(1)
    bayer = matrix if matrix is not None else (BAYER4 if n == 4 else BAYER8)
    n = bayer.shape[0]
    yy = np.arange(shape[0])[:, None] % n
    xx = np.arange(shape[1])[None, :] % n
    thr = ((bayer[yy, xx] + 0.5) / (n * n)).reshape(-1)
    total = lab.shape[0]
    idx = np.empty(total, np.uint8)
    err = np.empty(total)
    for s in range(0, total, 8192):
        e = min(total, s + 8192)
        sub = lab[s:e]
        dd = dists(sub, lab_pal)
        d0 = np.sqrt(dd.min(1))
        solid = dd.argmin(1)
        l2 = (sub * sub).sum(1)[:, None]
        lu = sub @ u.T
        lb = sub @ b.T
        t = np.clip((lu - bu) / uu, 0.0, 1.0)
        d2 = l2 - 2.0 * (lb + t * lu) + (bb + 2.0 * t * bu + t * t * uu)
        row = np.arange(len(sub))
        # v2.15: the grain of the pattern is a cost too (see GRAIN_COST)
        cost = d2 + grain * t * (1.0 - t) * uu
        order = np.argsort(cost, axis=1)[:, :FEW_PAIRS]
        pick = np.full(len(sub), -1, int)
        for c in range(order.shape[1]):
            cand = order[:, c]
            tk = t[row, cand]
            ok = (np.minimum(tk, 1.0 - tk) >= need[cand]) & (pick < 0)
            pick = np.where(ok, cand, pick)
        live = pick >= 0
        pick = np.maximum(pick, 0)
        if grain > 0:
            live &= cost[row, pick] < dd.min(1)     # the solid colour is cheaper
        tk = t[row, pick]
        mix = np.sqrt(np.maximum(d2[row, pick], 0.0))
        out = np.where(tk > thr[s:e], ii[pick], jj[pick])
        flat = d0 <= floor
        out = np.where(live, out, solid)
        out = np.where(flat, solid, out)
        idx[s:e] = out
        err[s:e] = np.where(live & ~flat, mix, d0)
    return idx.reshape(shape), err.reshape(shape)


# ordered2: how much closer (dE) the 50% mix must be than the solid colour,
# at 25, 50, 75 and 100% (below 25% it grows until 0% never mixes)
CHECKER_MARGIN = (2.0, 1.0, 0.0, -1.0)


def _checker_margin(strength):
    pct = strength_pct(strength)
    if pct < 25.0:
        return CHECKER_MARGIN[0] * 25.0 / max(pct, 1e-9)
    return _curve(pct, CHECKER_MARGIN)


def _checker_mix(lab, lab_pal, shape, strength=DITHER_DEFAULT):
    """ordered2: the 2x2 Bayer held at 50%, so N colours give 2N-1 tones.

    The palette is put in order of lightness (L*, then a*, b*), and each
    colour pairs only with its neighbour in that order. A pixel takes the
    closest of the N solid colours and the N-1 midpoints between neighbours;
    a midpoint is drawn as a 2x2 checkerboard of the two (the 2x2 Bayer at
    50%: the pixels with even x + y take the darker one). There are no 25% or
    75% mixes and no pairs of far colours, so the pattern stays one fine
    checker. Made for palettes that climb in lightness (the ladder palettes
    and grey mode); strength sets how much closer the mix must be than the
    solid colour before the checker is used (CHECKER_MARGIN).
    """
    margin = _checker_margin(strength)
    margin += SOLID_SPAN * (SOLID_PREF - 0.5)     # v2.16: dots vs solid
    lab_pal = np.asarray(lab_pal, np.float64)
    key = lab_pal
    if COLOR_SPACE != "lab" and not GREY_MODE:
        # the online measure's first number is red, not lightness: order the
        # ladder by the colours' real L*, a*, b*
        key = true_lab(lab_to_rgb(lab_pal).astype(np.float64))
    order = np.lexsort((key[:, 2], key[:, 1], key[:, 0]))
    ii, jj = order[:-1], order[1:]              # ii darker, jj lighter
    keep = ((lab_pal[ii] - lab_pal[jj]) ** 2).sum(1) > 1e-9
    ii, jj = ii[keep], jj[keep]
    mids = (lab_pal[ii] + lab_pal[jj]) / 2.0
    yy = np.arange(shape[0])[:, None]
    xx = np.arange(shape[1])[None, :]
    even = (((yy + xx) % 2) == 0).reshape(-1)
    total = lab.shape[0]
    idx = np.empty(total, np.uint8)
    err = np.empty(total)
    for s in range(0, total, 8192):
        e = min(total, s + 8192)
        sub = lab[s:e]
        dd = dists(sub, lab_pal)
        solid = dd.argmin(1)
        d0 = np.sqrt(dd.min(1))
        if len(mids):
            dm = dists(sub, mids)
            m = dm.argmin(1)
            d1 = np.sqrt(dm.min(1))
            use = d1 + margin < d0
            pair = np.where(even[s:e], ii[m], jj[m])
            idx[s:e] = np.where(use, pair, solid)
            err[s:e] = np.where(use, d1, d0)
        else:
            idx[s:e] = solid
            err[s:e] = d0
    return idx.reshape(shape), err.reshape(shape)


# Pattern dithers (as in the tiled palette quantizer by rilden). Each pixel
# picks N colours one after another: the first is the colour nearest to the
# pixel, each next one the colour nearest to the pixel plus a share (the
# weight) of the error the colours so far leave, added in linear light, so
# the N together mix to the pixel as the eye (and the TV) sees it. The N are
# sorted dark to light and the 2x2 cell below says which one each pixel shows:
# diagonal = Bayer 2x2, horizontal = lines along x, vertical = lines along y
# (columns: the composite video of a real Mega Drive blends them). 4 = four
# picks, five tones between two colours; 2 = two picks, a plain 50% mix.
PATTERN_CELLS = {
    "diagonal4": ((0, 3), (2, 1)), "horizontal4": ((0, 1), (3, 2)),
    "vertical4": ((0, 3), (1, 2)), "diagonal2": ((0, 1), (1, 0)),
    "horizontal2": ((0, 0), (1, 1)), "vertical2": ((0, 1), (0, 1)),
}
PATTERN_WEIGHT = (0.0, 0.35, 0.5, 0.75, 1.0)   # at 0, 25, 50, 75, 100%; 50% = the site's default
PATTERN_LUMA = np.array([0.299, 0.587, 0.114])


def _pattern_weight(strength):
    w = _curve(strength, PATTERN_WEIGHT, (0.0,) + STRENGTH_MARKS)
    # dots vs solid (see SOLID_PREF): less error carried when solid is preferred
    return float(min(1.0, w / np.sqrt(_solid_factor())))


def _pattern_mix(lab, lab_pal, shape, mode, strength=DITHER_DEFAULT):
    """diagonal/horizontal/vertical 2 and 4: see PATTERN_CELLS."""
    cell = np.asarray(PATTERN_CELLS[mode])
    n = 4 if mode.endswith("4") else 2
    w = _pattern_weight(strength)
    lab = np.asarray(lab, np.float64)
    lab_pal = np.asarray(lab_pal, np.float64)
    pal_lin = _srgb_to_linear(lab_to_rgb(lab_pal).astype(np.float64))
    pal_luma = pal_lin @ PATTERN_LUMA
    h, wd = shape
    pos = cell[np.arange(h)[:, None] % 2, np.arange(wd)[None, :] % 2].reshape(-1)
    total = lab.shape[0]
    idx = np.empty(total, np.uint8)
    err_out = np.empty(total)
    for s in range(0, total, 16384):
        e = min(total, s + 16384)
        src = lab[s:e]
        lin = _srgb_to_linear(lab_to_rgb(src).astype(np.float64))
        err = np.zeros_like(lin)
        cand = np.empty((e - s, n), np.int64)
        for k in range(n):
            c = np.clip(lin + w * err, 0.0, 1.0)
            j = dists(rgb_to_lab(_linear_to_srgb(c)), lab_pal).argmin(1)
            cand[:, k] = j
            err += lin - pal_lin[j]
        order = np.argsort(pal_luma[cand], axis=1, kind="stable")
        rows = np.arange(e - s)
        idx[s:e] = cand[rows, order[rows, pos[s:e]]]
        # the error the eye is left with: the N picks mixed in linear light
        mix = rgb_to_lab(_linear_to_srgb(pal_lin[cand].mean(1)))
        err_out[s:e] = np.sqrt(((mix - src) ** 2).sum(1))
    return idx.reshape(shape), err_out.reshape(shape)


ATKINSON_KERNEL = (
    (1, 0, 1 / 8), (2, 0, 1 / 8),
    (-1, 1, 1 / 8), (0, 1, 1 / 8), (1, 1, 1 / 8),
    (0, 2, 1 / 8),
)

STUCKI_KERNEL = (
    (1, 0, 8 / 42), (2, 0, 4 / 42),
    (-2, 1, 2 / 42), (-1, 1, 4 / 42), (0, 1, 8 / 42),
    (1, 1, 4 / 42), (2, 1, 2 / 42),
    (-2, 2, 1 / 42), (-1, 2, 2 / 42), (0, 2, 4 / 42),
    (1, 2, 2 / 42), (2, 2, 1 / 42),
)


# share of the error the diffusions spread, at 0, 25, 50, 75 and 100%: above
# 1 (100%) they overshoot a little, more dots than the old full
DIFFUSION_SHARE = (0.0, 0.65, 0.85, 1.0, 1.15)


def _diffusion_strength(strength):
    s = _curve(strength, DIFFUSION_SHARE, (0.0,) + STRENGTH_MARKS)
    # v2.16: dots vs solid (see SOLID_PREF): half the spread at 1, double at 0
    return float(min(max(1.0, s), s / np.sqrt(_solid_factor())))


FLOYD_KERNEL = ((1, 0, 7 / 16), (-1, 1, 3 / 16), (0, 1, 5 / 16), (1, 1, 1 / 16))

# How far (in Lab units) the diffused value may wander outside the box spanned
# by the palette. Without a bound, an area the palette cannot represent keeps
# pushing error forward until the value saturates and the output turns into
# extreme colours (v1 behaviour on riemersma/stucki "full").
DIFFUSE_MARGIN = 12.0

# v2.13: weight of the colour against the lightness: see "how the conversion
# measures a colour" at the top. The weight is already in the Lab values that
# reach the dithers, so the kernels below take cw2 = 1.


@_njit(cache=True)
def _nearest(p0, p1, p2, pal, cw2):
    best, bi = 1e30, 0
    for i in range(pal.shape[0]):
        d = (pal[i, 0] - p0) ** 2 + cw2 * ((pal[i, 1] - p1) ** 2 + (pal[i, 2] - p2) ** 2)
        if d < best:
            best, bi = d, i
    return bi


@_njit(cache=True)
def _diffuse_core(buf, pal, kern, strength, lo, hi, cw2):
    h, w = buf.shape[0], buf.shape[1]
    out = np.zeros((h, w), np.uint8)
    for y in range(h):
        ltr = (y % 2 == 0)
        for k in range(w):
            x = k if ltr else w - 1 - k
            for c in range(3):
                if buf[y, x, c] < lo[c]:
                    buf[y, x, c] = lo[c]
                elif buf[y, x, c] > hi[c]:
                    buf[y, x, c] = hi[c]
            i = _nearest(buf[y, x, 0], buf[y, x, 1], buf[y, x, 2], pal, cw2)
            out[y, x] = i
            e0 = (buf[y, x, 0] - pal[i, 0]) * strength
            e1 = (buf[y, x, 1] - pal[i, 1]) * strength
            e2 = (buf[y, x, 2] - pal[i, 2]) * strength
            for j in range(kern.shape[0]):
                dx = int(kern[j, 0])
                if not ltr:
                    dx = -dx
                nx = x + dx
                ny = y + int(kern[j, 1])
                if 0 <= nx < w and ny < h:
                    wt = kern[j, 2]
                    buf[ny, nx, 0] += e0 * wt
                    buf[ny, nx, 1] += e1 * wt
                    buf[ny, nx, 2] += e2 * wt
    return out


def _bounds(lab_pal):
    lab_pal = np.asarray(lab_pal, np.float64)
    return lab_pal.min(0) - DIFFUSE_MARGIN, lab_pal.max(0) + DIFFUSE_MARGIN


def _diffuse(lab_flat, lab_pal, shape, kernel, strength=0.85):
    """Serpentine error diffusion with a fixed kernel, error bounded by the palette."""
    h, w = shape
    buf = np.ascontiguousarray(lab_flat.reshape(h, w, 3), np.float64).copy()
    pal = np.ascontiguousarray(lab_pal, np.float64)
    lo, hi = _bounds(pal)
    kern = np.asarray(kernel, np.float64)
    return _diffuse_core(buf, pal, kern, float(strength), lo, hi, 1.0)


def _hilbert_order(shape):
    """Indices of all pixels sorted along a Hilbert curve."""
    h, w = shape
    n = 1
    while n < max(h, w):
        n <<= 1
    ys, xs = np.indices((h, w))
    x = xs.copy()
    y = ys.copy()
    d = np.zeros((h, w), np.int64)
    s = n >> 1
    while s:
        rx = (x & s) != 0
        ry = (y & s) != 0
        d += (s * s) * ((3 * rx.astype(np.int64)) ^ ry.astype(np.int64))
        rot = (~ry) & rx
        x[rot] = n - 1 - x[rot]
        y[rot] = n - 1 - y[rot]
        sw = ~ry
        x2 = np.where(sw, y, x)
        y2 = np.where(sw, x, y)
        x, y = x2, y2
        s >>= 1
    return np.argsort(d.ravel(), kind="stable")


RIEMERSMA_QUEUE = 16
RIEMERSMA_RATIO = 1.0 / 16.0   # weight of the oldest entry vs the newest


@_njit(cache=True)
def _riemersma_core(lab, order, pal, weights, strength, lo, hi, cw2):
    n = order.shape[0]
    q = weights.shape[0]
    queue = np.zeros((q, 3))
    out = np.zeros(lab.shape[0], np.uint8)
    head = 0                      # queue[head] is the newest entry
    for t in range(n):
        f = order[t]
        p = np.empty(3)
        for c in range(3):
            acc = 0.0
            for j in range(q):
                acc += queue[(head + j) % q, c] * weights[j]
            v = lab[f, c] + acc * strength
            if v < lo[c]:
                v = lo[c]
            elif v > hi[c]:
                v = hi[c]
            p[c] = v
        i = _nearest(p[0], p[1], p[2], pal, cw2)
        out[f] = i
        head = (head - 1) % q
        for c in range(3):
            # Riemersma's queue holds the error of the ORIGINAL pixel; v1 pushed
            # the corrected value, so every error was counted again and again.
            queue[head, c] = lab[f, c] - pal[i, c]
    return out


def _riemersma(lab_flat, lab_pal, shape, strength=0.85, queue_len=RIEMERSMA_QUEUE):
    """Riemersma dither: error queue along a Hilbert curve.

    Newest error weighs 1, the oldest RIEMERSMA_RATIO, exponential in between,
    as in the original paper. The weights are scaled to sum 1 so "strength"
    keeps the same meaning as in the kernel diffusions.
    """
    h, w = shape
    lab = np.ascontiguousarray(lab_flat.reshape(-1, 3), np.float64)
    pal = np.ascontiguousarray(lab_pal, np.float64)
    order = np.ascontiguousarray(_hilbert_order(shape), np.int64)
    r = RIEMERSMA_RATIO ** (1.0 / (queue_len - 1))
    weights = r ** np.arange(queue_len)
    weights = weights / weights.sum()
    lo, hi = _bounds(pal)
    return _riemersma_core(lab, order, pal, weights, float(strength), lo, hi,
                           1.0).reshape(h, w)


def _box3(img):
    """3x3 box blur of an (h, w, c) image, edge padded."""
    p = np.pad(img, ((1, 1), (1, 1), (0, 0)), mode="edge")
    h, w = img.shape[:2]
    return sum(p[dy:dy + h, dx:dx + w] for dy in range(3) for dx in range(3)) / 9.0


# v2.10: share of the per-pixel (grain) error in the NORMAL vs SHADOW decision.
# The dither scores (3x3 blur for the diffusions, perfect pair mix for the
# ordered ones) forgive the dots, so a dotted normal tile tied with a smooth,
# faithful shadow tile and the shadow margin kept the dots (dark pit of
# a cave background). Only that decision sees the grain: used to pick among the
# normal palettes too, it flattened skies into 8x8 solid patches.
DITHER_GRAIN_W = 0.25


def _dither_error(lab_flat, lab_pal, idx, shape):
    """Error a dithered result really leaves, as the eye mixes it (3x3 blur)."""
    h, w = shape
    src = _box3(lab_flat.reshape(h, w, 3))
    got = _box3(np.asarray(lab_pal, np.float64)[idx.reshape(h, w)])
    return np.sqrt(((src - got) ** 2).sum(2))


def _paint_lab_err(lab, lab_pal, shape, mode, strength=DITHER_DEFAULT):
    """Paint the pixels and return the error each one is left with."""
    if mode != "none" and strength_pct(strength) <= 0.0:
        mode = "none"                    # 0%: no dots
    dd = dists(lab, lab_pal)
    row = np.arange(len(dd))
    if mode == "none":
        i0 = dd.argmin(1)
        return i0.reshape(shape), np.sqrt(dd[row, i0]).reshape(shape)
    ordered = None
    if mode == "ordered2":
        ordered = _checker_mix(lab, lab_pal, shape, strength)
    elif mode.startswith("ordered"):
        ordered = _ordered_mix(lab, lab_pal, shape, 4 if mode.endswith("4") else 8,
                               strength)
    elif mode == "halftone":
        ordered = _ordered_mix(lab, lab_pal, shape, 4, strength, matrix=HALFTONE4)
    elif mode == "bluenoise":
        ordered = _ordered_mix(lab, lab_pal, shape, 16, strength, matrix=BLUE16)
    elif mode in PATTERN_CELLS:
        ordered = _pattern_mix(lab, lab_pal, shape, mode, strength)
    if ordered is not None:
        return ordered
    s = _diffusion_strength(strength)
    if mode == "atkinson":
        out = _diffuse(lab, lab_pal, shape, ATKINSON_KERNEL, s)
    elif mode == "stucki":
        out = _diffuse(lab, lab_pal, shape, STUCKI_KERNEL, s)
    elif mode == "riemersma":
        out = _riemersma(lab, lab_pal, shape, s)
    else:
        out = floyd(lab, lab_pal, shape, s)
    # v1 returned the nearest-colour error here, so a tile chose its palette
    # by a number that had nothing to do with the dithered pixels it received
    return out, _dither_error(lab, lab_pal, out, shape)


def _paint_lab(lab, lab_pal, shape, mode, strength=DITHER_DEFAULT):
    return _paint_lab_err(lab, lab_pal, shape, mode, strength)[0]


def floyd(lab_flat, lab_pal, shape, strength=0.85):
    """Floyd-Steinberg, serpentine, through the shared bounded diffusion core."""
    return _diffuse(lab_flat, lab_pal, shape, FLOYD_KERNEL, strength)


def bands_of(h, n):
    if n <= 1:
        return [(0, h)]
    step = max(8, (h // 8 // n) * 8)
    cuts = [0]
    for _ in range(n - 1):
        cuts.append(min(h - 8, cuts[-1] + step))
    cuts.append(h)
    return [(cuts[i], cuts[i + 1]) for i in range(n) if cuts[i + 1] > cuts[i]]


def paint(rgb, pals, resp, bands):
    h, w = rgb.shape[:2]
    base = 1
    idx = np.zeros((h, w), np.uint8)
    for i, (y0, y1) in enumerate(bands):
        sub = rgb[y0:y1]
        lab = rgb_to_lab(sub).reshape(-1, 3)
        colors = np.asarray(pals[i], np.uint8)[base:]
        idx[y0:y1] = _paint_lab(lab, rgb_to_lab(colors), sub.shape[:2], resp["dithering"],
                                resp.get("dither_strength", DITHER_DEFAULT)) + base
    if resp.get("key") is not None:
        idx[backdrop_mask(rgb, resp)] = 0
    band_tile = np.array([next(i for i, (a, b) in enumerate(bands) if a <= cy * 8 < b)
                          for cy in range(h // 8)], np.uint8)
    return idx, band_tile


# --------------------------------------------------------------------------
# tiles
# --------------------------------------------------------------------------
def to_tiles(idx):
    h, w = idx.shape
    t = idx.reshape(h // 8, 8, w // 8, 8).transpose(0, 2, 1, 3).reshape(-1, 8, 8)
    return np.ascontiguousarray(t, np.uint8)


def from_tiles(t, h, w):
    nh, nw = h // 8, w // 8
    return t.reshape(nh, nw, 8, 8).transpose(0, 2, 1, 3).reshape(h, w)


def dedup(tiles):
    """Equal and mirrored (H, V, HV) tiles become one; the map keeps the mirror."""
    bank, uniq, tilemap = {}, [], []
    for t in tiles:
        found = None
        for hf in (0, 1):
            for vf in (0, 1):
                tt = t
                if hf:
                    tt = tt[:, ::-1]
                if vf:
                    tt = tt[::-1, :]
                i = bank.get(np.ascontiguousarray(tt).tobytes())
                if i is not None:
                    found = (i, hf, vf)
                    break
            if found:
                break
        if found is None:
            i = len(uniq)
            bank[np.ascontiguousarray(t).tobytes()] = i
            uniq.append(np.ascontiguousarray(t))
            found = (i, 0, 0)
        tilemap.append(found)
    return np.array(uniq, np.uint8), np.array(tilemap, np.int32).reshape(-1, 3)


def rebuild(uniq, tilemap, h, w):
    nh, nw = h // 8, w // 8
    out = np.empty((nh, nw, 8, 8), np.uint8)
    for cy in range(nh):
        for cx in range(nw):
            i, hf, vf = tilemap[cy * nw + cx]
            t = uniq[i]
            if hf:
                t = t[:, ::-1]
            if vf:
                t = t[::-1, :]
            out[cy, cx] = t
    return out.transpose(0, 2, 1, 3).reshape(h, w)


def _kmeans_rgb(X, k, seed=0, iterations=10):
    rnd = np.random.default_rng(seed)
    k = min(k, len(X))
    cent = X[rnd.choice(len(X), k, replace=False)].copy()
    for _ in range(iterations):
        d = np.maximum((X * X).sum(1)[:, None] + (cent * cent).sum(1)[None, :] - 2 * X @ cent.T, 0)
        m = d.argmin(1)
        new = cent.copy()
        for j in range(k):
            sel = m == j
            if sel.any():
                new[j] = X[sel].mean(0)
        if np.abs(new - cent).max() < 0.5:
            cent = new
            break
        cent = new
    d = np.maximum((X * X).sum(1)[:, None] + (cent * cent).sum(1)[None, :] - 2 * X @ cent.T, 0)
    return cent, d.argmin(1)


# One view = 320 x VIEW_H px. NTSC H40 shows 224 lines (28 tiles); PAL V30
# shows 240 (30 tiles). v1 always measured 240 while the generated C code sets
# 224, so the NTSC cap was 2 tile rows stricter than the screen. Default 224;
# --view-height 240 for PAL.
WIN_W, WIN_H = 40, 28


def set_view_height(px):
    global WIN_H
    if px not in (224, 240):
        raise SystemExit("view height must be 224 (NTSC) or 240 (PAL)")
    WIN_H = px // 8


# v2.14: scroll margin. A game that scrolls pixel by pixel shows, between two
# tile steps, part of one more tile column (41) and one more tile row: all of
# them are in VRAM at once. On, the per-view cap counts the windows one tile
# wider and taller (on an axis no longer than the view, nothing changes).
SCROLL_MARGIN = 0


def set_scroll_margin(on):
    """Scroll margin on or off (see above). Returns the state."""
    global SCROLL_MARGIN
    if isinstance(on, str):
        t = on.strip().lower()
        if t in ("on", "yes", "1", "true"):
            on = True
        elif t in ("off", "no", "0", "false", "none", ""):
            on = False
        else:
            raise SystemExit(f"scroll margin {on!r}: use on or off")
    SCROLL_MARGIN = 1 if on else 0
    return bool(SCROLL_MARGIN)


def scroll_margin():
    return bool(SCROLL_MARGIN)


def view_label():
    if SCROLL_MARGIN:
        return f"{(WIN_W + 1) * 8}x{(WIN_H + 1) * 8} (320x{WIN_H * 8} + scroll margin)"
    return f"320x{WIN_H * 8}"


def view_height_px():
    """The view height in use (224 or 240). Modules that star-import this one
    must call it: their own WIN_H is a copy taken at import time."""
    return WIN_H * 8
WIN_STEP = 1                 # one tile = 8 px per slide, both axes


def windows_of(nh, nw):
    """Every complete 320x240 view, sliding one tile (8 px) at a time.

    Coordinates are tile ranges (x0, x1, y0, y1), end exclusive. The window
    never leaves the image: the last origin is nh - WIN_H / nw - WIN_W. On an
    axis smaller than the window the whole axis is used (a single position).
    """
    ww, wh = min(WIN_W + SCROLL_MARGIN, nw), min(WIN_H + SCROLL_MARGIN, nh)
    for y0 in range(0, nh - wh + 1, WIN_STEP):
        for x0 in range(0, nw - ww + 1, WIN_STEP):
            yield x0, x0 + ww, y0, y0 + wh


def tile_ids(idx):
    """Canonical tile id per position, after mirror dedup.

    Only the 4-bit colour index matters: palette (PNG bits 4-5) and
    normal/shadow priority (bit 7) are map attributes, not part of the drawing.
    """
    _, tilemap = dedup(to_tiles(np.asarray(idx, np.uint8) & 0x0F))
    return tilemap[:, 0]


def window_peak(ids):
    """Worst sliding 320x240 view of an id grid.

    Returns (unique tiles, x0, y0, x1, y1, windows) in tile coordinates, end
    exclusive. If the image is smaller than a view on an axis, the whole image
    is the only view.
    """
    ids = np.asarray(ids)
    nh, nw = ids.shape
    best = (-1, 0, 0, 0, 0)
    nwin = 0
    for x0, x1, y0, y1 in windows_of(nh, nw):
        n = int(np.unique(ids[y0:y1, x0:x1]).size)
        nwin += 1
        if n > best[0]:
            best = (n, x0, y0, x1, y1)
    if nwin == 0:
        return (int(np.unique(ids).size), 0, 0, nw, nh, 1)
    return best + (nwin,)


def window_peak_of(idx):
    """Worst sliding 320x240 view of the 4-bit index image."""
    h, w = idx.shape
    return window_peak(tile_ids(idx).reshape(h // 8, w // 8))


def max_window_tiles(idx):
    """Worst view: the most unique tiles inside a 320x240 sliding window."""
    return window_peak_of(idx)[0]


def count_for_cap(idx, resp):
    """The number the tile cap is compared against: whole image or one view."""
    if resp.get("cap_scope", "image") == "view":
        return max_window_tiles(idx)
    return len(dedup(to_tiles(idx))[0])


def snap_colors(cols):
    """Snap a list of colors to the MD grid without building a huge matrix."""
    out = []
    for i in range(0, len(cols), 4096):
        c = cols[i:i + 4096]
        lab = rgb_to_lab(c.astype(np.float64))
        out.append(MD_GRID_RGB[dists(lab, MD_GRID_LAB).argmin(1)])
    return np.concatenate(out) if out else cols


def preflight(rgb):
    """What the image asks for, before any question is asked.

    Colors: distinct RGB values in the file and how many survive the snap to the
    512-color MD grid - the second one is the real ceiling for the conversion.
    Tiles: how many 8x8 tiles the image has and the worst 320x240 sliding view
    of the image, which is the number the tile cap has to deal with.
    """
    h, w = rgb.shape[:2]
    u = rgb.astype(np.uint32)
    packed = (u[..., 0] << 16) | (u[..., 1] << 8) | u[..., 2]
    uniq = np.unique(packed)
    cores = int(uniq.size)

    cols = np.stack([(uniq >> 16) & 255, (uniq >> 8) & 255, uniq & 255], 1).astype(np.uint8)
    sn = snap_colors(cols).astype(np.uint32)
    cores_md = int(np.unique((sn[:, 0] << 16) | (sn[:, 1] << 8) | sn[:, 2]).size)

    nh, nw = h // 8, w // 8
    blk = rgb[:nh * 8, :nw * 8].reshape(nh, 8, nw, 8, 3).transpose(0, 2, 1, 3, 4)
    flat = np.ascontiguousarray(blk).reshape(nh * nw, 192)
    uniq_tiles, ids = np.unique(flat, axis=0, return_inverse=True)
    ids = ids.reshape(nh, nw)

    # mirror dedup on the source drawing: H, V and HV variants share one id
    canon, canon_of = {}, np.empty(len(uniq_tiles), np.int64)
    for k, u in enumerate(uniq_tiles):
        t = u.reshape(8, 8, 3)
        variants = (t, t[:, ::-1], t[::-1], t[::-1, ::-1])
        key = min(v.tobytes() for v in variants)
        if key not in canon:
            canon[key] = len(canon)
        canon_of[k] = canon[key]
    ids = canon_of[ids]

    pior, px0, py0, px1, py1, nwin = window_peak(ids)
    return {"cores": cores, "cores_md": cores_md, "tiles": nh * nw,
            "tiles_unicos": len(canon),
            "pior_tela": pior, "pior_x0": px0, "pior_y0": py0,
            "pior_x1": px1, "pior_y1": py1, "janelas": nwin,
            "w": w, "h": h}


def print_preflight(info):
    print(f"\nimage: {info['w']}x{info['h']} px")
    print(f"  colors: {info['cores']} in the file \u00b7 {info['cores_md']} on the MD grid")
    if info["tiles"] == info["pior_tela"]:
        print(f"  tiles: {info['tiles']} slots \u00b7 worst {view_label()} view has "
              f"{info['pior_tela']} unique")
    else:
        print(f"  tiles: {info['tiles']} slots in the image \u00b7 worst {view_label()} view has "
              f"{info['pior_tela']} unique")
    if "tiles_unicos" in info:
        print(f"  unique tiles in the whole image: {info['tiles_unicos']} "
              f"(mirrors deduped)")
    print(f"    sliding {view_label()} window, 8 px steps, {info['janelas']} windows, "
          f"mirrors deduped: peak at x={info['pior_x0'] * 8}..{info['pior_x1'] * 8} "
          f"y={info['pior_y0'] * 8}..{info['pior_y1'] * 8} px")
    print("    (source drawing estimate; report.md measures the converted "
          "4-bit indices)")


def _vars4(t):
    """The four mirror variants: normal, H, V, HV."""
    return (t, t[:, ::-1], t[::-1], t[::-1, ::-1])


MERGE_BATCH = 16   # merges per view per pass; the next pass recomputes neighbours
_DEBUG_REDUCE = bool(os.environ.get("MD_REDUCE_DEBUG"))
VIEW_SPREAD_X = 20   # tiles between the views scored in one pass (half a view)
MERGE_NEIGHBOURS = 4   # nearest partners per pattern rescored with the group cost


def _blur8(x):
    """3x3 box blur of an (N, 8, 8, C) array, edge padded."""
    p = np.pad(x, ((0, 0), (1, 1), (1, 1), (0, 0)), mode="edge")
    return sum(p[:, dy:dy + 8, dx:dx + 8]
               for dy in range(3) for dx in range(3)) / 9.0


def reduce_tiles_windows(idx, pals, tile_pal, budget, seed=0, space_w=100.0):
    """Merge tiles until every 320x240 sliding view fits the budget.

    Views slide 8 px at a time, so the same tile belongs to many views. A tile
    pattern is merged into another globally, choosing the best mirror: the
    drawing disappears from every view at once, so a view can only lose a
    distinct tile, never gain one. That makes the cap monotonic and guarantees
    every camera position, not just fixed blocks.

    The merge cost is not just the average Lab distance. It also penalizes:
    - a different number of index-0 (backdrop/key) pixels, which otherwise
      clones white holes into dark areas;
    - a different edge energy, which otherwise clones text/logo into clouds;
    - a different palette, which would paint the target indices with the
      wrong colours;
    - distance between the two patterns inside the image, which otherwise
      clones a block from the other side of the screen.
    A blurred term keeps the decision on what the eye sees instead of on the
    dither noise. Palette and normal/shadow priority stay per map position.
    """
    h, w = idx.shape
    nh, nw = h // 8, w // 8
    idx4 = np.ascontiguousarray(idx, np.uint8) & 0x0F
    uniq, tilemap = dedup(to_tiles(idx4))
    npat = len(uniq)
    mapa = tilemap[:, 0].reshape(nh, nw)
    mfl = (tilemap[:, 1] | (tilemap[:, 2] << 1)).reshape(nh, nw)

    # Every pattern drawn with EVERY palette (Vp[palette, mirror, pattern]).
    # A merged position keeps its own palette, so pattern b must be judged as
    # it will look in a's palette. v1 drew each pattern only in its own most
    # used palette: the same indices that are blue in one palette are white in
    # another, and its PAL_W penalty (20000) was tiny next to the distances
    # (~10^5), so blue dress tiles came back white.
    # v1 also built the HV mirror as lp[::-1, ::-1, :], which reversed the
    # ORDER OF THE PATTERNS instead of the rows: every HV comparison was made
    # against some other tile.
    pal_arr = np.asarray(pals, np.uint8)
    npal = len(pal_arr)
    uses = np.zeros((npat, npal), np.int32)
    np.add.at(uses, (mapa.ravel(), tile_pal.reshape(-1)), 1)
    pal_mode = uses.argmax(1)
    Vp = np.empty((npal, 4, npat, 192), np.float32)
    for p in range(npal):
        lp = pal_arr[p][uniq].astype(np.float64)
        lp = rgb_to_lab(lp.reshape(-1, 3)).reshape(npat, 8, 8, 3)
        lp = lp + 1.0 * _blur8(lp)
        Vp[p, 0] = lp.reshape(npat, -1)
        Vp[p, 1] = lp[:, :, ::-1].reshape(npat, -1)
        Vp[p, 2] = lp[:, ::-1, :].reshape(npat, -1)
        Vp[p, 3] = lp[:, ::-1, ::-1].reshape(npat, -1)

    def feat(k, f, p):
        """Pattern(s) k under mirror(s) f drawn in palette(s) p."""
        return Vp[p, f, k]

    # pattern statistics used by the merge penalty
    zero = (uniq == 0).sum(axis=(1, 2)).astype(np.float32)
    grid = uniq.astype(np.float32)
    edge = (np.abs(np.diff(grid, axis=2)).mean(axis=(1, 2))
            + np.abs(np.diff(grid, axis=1)).mean(axis=(1, 2)))
    flat = mapa.ravel()
    cnt = np.bincount(flat, minlength=npat).astype(np.float32)
    yy = np.repeat(np.arange(nh, dtype=np.float32), nw)
    xx = np.tile(np.arange(nw, dtype=np.float32), nh)
    cy = np.bincount(flat, weights=yy, minlength=npat) / np.maximum(cnt, 1)
    cx = np.bincount(flat, weights=xx, minlength=npat) / np.maximum(cnt, 1)

    KEY_W, EDGE_W = 5000.0, 300.0
    SPACE_W = float(space_w)
    edge_q = float(np.quantile(edge, 0.90))
    zero_q = float(np.quantile(zero, 0.90))
    # Text, logos and white details are expensive to lose: make them the last
    # sources chosen for the merge, so the reduction eats flat clouds first.
    importance = (1.0 + 6.0 * (edge >= edge_q)
                  + 6.0 * (zero >= zero_q)).astype(np.float32)


    parent = np.arange(npat)
    flip = np.zeros(npat, np.int32)
    alive = np.ones(npat, bool)
    # every live pattern carries the ORIGINAL patterns merged into it, with the
    # mirror each one needs to be drawn from the root
    members = {k: [k] for k in range(npat)}
    mflip = np.zeros(npat, np.int32)
    cnt0 = cnt.copy()

    gc_cache = {}

    def group_cost(a, b, f):
        """Mean distance (per use) from every original pattern drawn by root a
        to root b's drawing under mirror f: the damage the merge really does.
        Comparing only the two roots let a chain drift: light grey -> grey ->
        dark grey -> black, each step small, the arm turned black."""
        key = (a, b, f)
        if key in gc_cache:
            return gc_cache[key]
        ms = np.asarray(members[a], np.int64)
        fs = mflip[ms] ^ f
        pm = pal_mode[ms]
        d = ((feat(ms, 0, pm) - feat(np.full(len(ms), b), fs, pm)) ** 2).sum(1)
        w = cnt0[ms]
        gc_cache[key] = v = float((d * w).sum() / max(float(w.sum()), 1e-9))
        return v

    def resolve(k):
        f = 0
        while parent[k] != k:
            f ^= int(flip[k])
            k = int(parent[k])
        return int(k), f

    def apply():
        r = [resolve(k) for k in range(npat)]
        rk = np.array([x[0] for x in r], np.int32)
        rf = np.array([x[1] for x in r], np.int32)
        return rk[mapa], rf[mapa]

    passes = 0
    _t0 = time.time()
    while True:
        m2, f2 = apply()
        views, over = [], []
        for x0, x1, y0, y1 in windows_of(nh, nw):
            ids = set(m2[y0:y1, x0:x1].ravel())
            views.append((x0, x1, y0, y1, ids))
            if len(ids) > budget:
                over.append(len(views) - 1)
        if not over:
            break
        passes += 1

        cand = np.array(sorted(set().union(*(views[k][4] for k in over))), np.int32)
        cand = cand[alive[cand]]
        if len(cand) < 2:
            break
        # Distances are computed per scored view (at most one view of tiles,
        # 1120x1120), not for every candidate pair: on a wide pan the full
        # matrix had 7000+ x 7000+ cells per mirror, ran out of memory and
        # pushed the machine into swapping for minutes per pass.
        def pair_dist(ci):
            """dist[x, y]: candidate ci[x] replaced by ci[y] (both drawn in
            ci[x]'s palette, best mirror) plus the key/edge/space penalty."""
            ks = cand[ci]
            n = len(ks)
            dd = np.full((n, n), np.inf, np.float32)
            ff = np.zeros((n, n), np.int32)
            pc = pal_mode[ks]
            for p in np.unique(pc):
                rows = np.nonzero(pc == p)[0]
                A = Vp[p, 0, ks[rows]]
                for f in range(4):
                    B = Vp[p, f, ks]
                    d = (A * A).sum(1)[:, None] + (B * B).sum(1)[None, :] - 2.0 * A @ B.T
                    sub_d, sub_f = dd[rows], ff[rows]
                    m = d < sub_d
                    dd[rows] = np.where(m, d, sub_d)
                    ff[rows] = np.where(m, f, sub_f)
            zc, ec = zero[ks], edge[ks]
            dy = cy[ks][:, None] - cy[ks][None, :]
            dx = cx[ks][:, None] - cx[ks][None, :]
            dd += (KEY_W * np.abs(zc[:, None] - zc[None, :])
                   + EDGE_W * np.abs(ec[:, None] - ec[None, :])
                   + SPACE_W * np.sqrt(dy * dy + dx * dx))
            dd[np.arange(n), np.arange(n)] = np.inf
            dd[:, ~alive[ks]] = np.inf
            return dd, ff

        # Pair choice (v2.1). v1 ranked merges by distance x number of uses, so
        # a tile used once - a detail of an arm or a face - was the cheapest
        # thing to destroy, and it went to whatever partner was left: on the Rei
        # image a 1.3 dE tile became an 82 dE one. It also took the first of an
        # UNSORTED list of 8 global neighbours that happened to be in the view.
        # Now every pattern looks for its nearest partner among ALL the live
        # patterns of the view, the merge is ranked by how different the two
        # drawings are (the use count only breaks ties), the rarer of the two is
        # the one replaced, and a pass takes a small batch so the next pass
        # recomputes the neighbours instead of forcing worse leftovers.
        col = {int(p): i for i, p in enumerate(cand)}
        pairs = []
        # Views slide 8 px, so neighbouring views share almost every tile: a
        # wide pan has thousands of them and scoring each one made a single
        # pass take minutes. Per pass, score only over-budget views at least
        # half a view apart (fullest first); the rest are caught next pass.
        spread = []
        for vi in sorted(over, key=lambda v: -len(views[v][4])):
            x0, _, y0, _ = views[vi][:4]
            if all(abs(x0 - views[u][0]) >= VIEW_SPREAD_X
                   or abs(y0 - views[u][2]) >= max(1, WIN_H // 2) for u in spread):
                spread.append(vi)
        for vi in spread:
            x0, x1, y0, y1, ids = views[vi]
            ins = np.array(sorted(col[int(p)] for p in ids if alive[p] and int(p) in col),
                           np.int64)
            if len(ins) < 2:
                continue
            batch = max(1, min(len(ins) - budget, MERGE_BATCH))
            sub, subf = pair_dist(ins)
            kk = min(MERGE_NEIGHBOURS, len(ins) - 1)
            near = np.argpartition(sub, kk - 1, axis=1)[:, :kk]
            props = []
            for r, ai in enumerate(ins):
                best_p = None
                for c in near[r]:
                    bi = int(ins[c])
                    if not np.isfinite(sub[r, c]):
                        continue
                    # v2.12: the DIRECTION (which of the two is replaced) is
                    # chosen by the total damage, cost per use x uses. The per
                    # use mean alone let a clean tile used 41 times be replaced
                    # by a dotted one used 3 times, again and again, until one
                    # dotted tile was repeated 54 times: a grid of black dots
                    # on a flat grey (a distant plane). The ranking among pairs
                    # still uses the per use cost, so rare details are not the
                    # first thing destroyed (the v1 problem).
                    opts = []
                    for x, y in ((r, int(c)), (int(c), r)):   # both directions
                        if not np.isfinite(sub[x, y]):
                            continue
                        a, b = int(cand[ins[x]]), int(cand[ins[y]])
                        f = int(subf[x, y])
                        pa = int(pal_mode[a])
                        raw = float(((feat(a, 0, pa) - feat(b, f, pa)) ** 2).sum())
                        pen = float(sub[x, y]) - raw   # key/edge/space/palette
                        per_use = (group_cost(a, b, f) + pen) * float(importance[a])
                        cost = per_use * (1.0 + 0.05 * np.log1p(float(cnt[a])))
                        opts.append((per_use * float(cnt[a]), cost, a, b, f))
                    if opts:
                        _, cost, a, b, f = min(opts)
                        if best_p is None or cost < best_p[0]:
                            best_p = (cost, a, b, f)
                if best_p is not None:
                    props.append(best_p)
            props.sort()
            taken, used_v = 0, set()
            for cost, a, b, f in props:
                if taken >= batch:
                    break
                if a in used_v or b in used_v:
                    continue
                pairs.append((cost, a, b, f))
                used_v.update((a, b))
                taken += 1

        if _DEBUG_REDUCE:
            print(f"    [reduce] pass {passes}: {len(over)} views over, "
                  f"{len(spread)} scored, {len(cand)} candidates, "
                  f"{len(pairs)} pairs, peak {max(len(v[4]) for v in views)}, "
                  f"{time.time() - _t0:.0f}s", file=sys.stderr, flush=True)
        if not pairs:
            break
        pairs.sort()
        used = set()
        # v1 applied every proposal of every over-budget view at once. Views
        # overlap, so the merges added up far past the budget (cap 300 ended
        # at a 196 peak). Now each merge is counted against the live views and
        # is only taken while a view that holds both patterns is still over.
        live = [set(v[4]) for v in views]
        for cost, a, b, f in pairs:
            if not alive[a] or not alive[b] or a in used or b in used:
                continue
            helps = any(len(s) > budget and a in s and b in s for s in live)
            if not helps:
                continue
            parent[a] = b
            flip[a] = f
            alive[a] = False
            cnt[b] += cnt[a]
            for m in members[a]:
                mflip[m] ^= f
            members[b].extend(members.pop(a))
            for key in [k for k in gc_cache if k[0] in (a, b) or k[1] in (a, b)]:
                del gc_cache[key]
            used.update((a, b))
            for s in live:
                if a in s:
                    s.discard(a)
                    s.add(b)
        if passes > 4 * npat:
            break

    m2, f2 = apply()
    rec = np.empty((nh, nw, 8, 8), np.uint8)
    for r in range(nh):
        for c in range(nw):
            # mfl is how this position mirrors its own pattern; f2 is how the
            # pattern mirrors the one it was merged into. v1 dropped mfl, so
            # every mirrored copy came back unmirrored, merged or not.
            rec[r, c] = _vars4(uniq[m2[r, c]])[f2[r, c] ^ mfl[r, c]]
    out_idx = rec.transpose(0, 2, 1, 3).reshape(nh * 8, nw * 8)
    return np.ascontiguousarray(out_idx, np.uint8), tile_pal.copy()


LOCAL_SPACE_W = 1500.0   # sprite mode: distance penalty 15x the default


def reduce_tiles_windows_local(idx, pals, tile_pal, budget, seed=0):
    """View reduction for sprites/transparent objects: merges stay local.

    A merge that reuses a tile from far away is what destroys an arm or a face.
    v1 ran a k-means per over-budget view, one view after the other: centroids
    of dithered tiles became flat blocks, and every reduced view changed its
    neighbours, which were then reduced again (cap 300 ended at a 151-213
    peak). Now it is the same budget-aware global merge, with the distance
    penalty raised so a replacement tile comes from the same area.
    """
    return reduce_tiles_windows(idx, pals, tile_pal, budget, seed, space_w=LOCAL_SPACE_W)


def reduce_tiles(idx, pals, tile_pal, budget, seed=0):
    """8x8 block VQ that keeps real tiles.

    Clustering runs on what the eye sees (Lab plus a blurred copy, the same
    feature as the global merge), and every cluster is replaced by its MEDOID:
    the member tile closest to the centre, with its own pixels and palette.
    v1 used the centroid itself: the average of dithered tiles is a flat
    in-between tone, repainted without dither, which produced the flat grey
    8x8 blocks. A medoid is a pattern that already exists, so a reduced view
    never hands its neighbours a brand new drawing either.
    """
    h, w = idx.shape
    nh, nw = h // 8, w // 8
    T = to_tiles(idx)
    if budget >= len(dedup(T)[0]):
        return idx, tile_pal
    flat = tile_pal.reshape(-1)
    pal_arr = np.asarray(pals, np.float64)
    rgbt = pal_arr[flat[:, None, None], T]
    lab = rgb_to_lab(rgbt.reshape(-1, 3)).reshape(len(T), 8, 8, 3)
    X = (lab + _blur8(lab)).reshape(len(T), 192)
    C, tilemap = _kmeans_rgb(X, budget, seed)
    Tn = np.zeros((len(C), 8, 8), np.uint8)
    Cpal = np.zeros(len(C), np.uint8)
    for j in range(len(C)):
        members = np.nonzero(tilemap == j)[0]
        if not len(members):
            continue
        d = ((X[members] - C[j]) ** 2).sum(1)
        m = int(members[int(d.argmin())])
        Tn[j] = T[m]
        Cpal[j] = flat[m]
    new_idx = from_tiles(np.ascontiguousarray(Tn[tilemap], np.uint8), h, w)
    return new_idx, Cpal[tilemap].reshape(nh, nw)





def metrics(ref_rgb, new_rgb):
    a = rgb_to_lab(ref_rgb.reshape(-1, 3))
    b = rgb_to_lab(new_rgb.reshape(-1, 3))
    de = np.sqrt(((a - b) ** 2).sum(1))
    return {"de_mean": float(de.mean()), "de_p95": float(np.percentile(de, 95)),
            "de_max": float(de.max())}


PERCEIVED_SIGMA = 1.0   # px: how far the eye mixes neighbouring dots


def _srgb_to_linear(c):
    c = c / 255.0
    return np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)


def _linear_to_srgb(c):
    c = np.clip(c, 0.0, 1.0)
    return 255.0 * np.where(c <= 0.0031308, 12.92 * c, 1.055 * c ** (1 / 2.4) - 0.055)


def _gauss(img, sigma):
    r = max(1, int(3 * sigma))
    k = np.exp(-(np.arange(-r, r + 1) ** 2) / (2.0 * sigma * sigma))
    k /= k.sum()
    p = np.pad(img, ((r, r), (0, 0), (0, 0)), mode="edge")
    img = sum(k[i] * p[i:i + img.shape[0]] for i in range(2 * r + 1))
    p = np.pad(img, ((0, 0), (r, r), (0, 0)), mode="edge")
    return sum(k[i] * p[:, i:i + img.shape[1]] for i in range(2 * r + 1))


def percebido(ref_rgb, new_rgb, mask=None, sigma=PERCEIVED_SIGMA):
    """What the eye sees when a dither is on.

    Per-pixel error always rises with dithering - that is what dithering does.
    The number that matters is the error left after the eye mixes the dots.
    Light mixes linearly, so both images are blurred in linear light (Gaussian)
    and compared in Lab, over the pixels of mask (2-D images required).
    """
    a = _linear_to_srgb(_gauss(_srgb_to_linear(ref_rgb.astype(np.float64)), sigma))
    b = _linear_to_srgb(_gauss(_srgb_to_linear(new_rgb.astype(np.float64)), sigma))
    if mask is not None:
        a, b = a[mask], b[mask]
    return metrics(a.reshape(-1, 3), b.reshape(-1, 3))["de_mean"]


# --------------------------------------------------------------------------
# complete result
# --------------------------------------------------------------------------
HL_MIN_GAIN = 1.0    # dE a tile must gain to be worth a highlight sprite
SPRITES_SCREEN, SPRITES_LINE, SPRITE_PX_LINE = 80, 20, 320   # H40 VDP limits


def highlight_sprites(win):
    """How many sprites would draw the highlight of the tiles in win.

    Highlight needs a sprite pixel of PAL3 index 14 over the area. Sprites are
    1..4 x 1..4 tiles; this covers win greedily (top-left first, the box
    trimmed to the winning tiles inside it), then checks the VDP limits per
    screen view (sprites that touch the view), per scanline (sprites and
    sprite pixels on the worst line) and the VRAM the sprite patterns take.
    """
    win = np.asarray(win, bool)
    nh, nw = win.shape
    left = win.copy()
    boxes = []
    for r in range(nh):
        for c in range(nw):
            if not left[r, c]:
                continue
            blk = left[r:r + 4, c:c + 4]
            rr, cc = np.nonzero(blk)
            bh, bw = int(rr.max()) + 1, int(cc.max()) + 1
            boxes.append((r, c, bh, bw))
            left[r:r + bh, c:c + bw] = False
    line_n = np.zeros(nh, np.int32)
    line_px = np.zeros(nh, np.int32)
    for r, c, bh, bw in boxes:
        line_n[r:r + bh] += 1
        line_px[r:r + bh] += bw * 8
    view_max = 0
    if boxes:
        b = np.asarray(boxes)
        for x0, x1, y0, y1 in windows_of(nh, nw):
            hit = ((b[:, 0] < y1) & (b[:, 0] + b[:, 2] > y0)
                   & (b[:, 1] < x1) & (b[:, 1] + b[:, 3] > x0))
            view_max = max(view_max, int(hit.sum()))
    out = {"sprites": len(boxes),
           "sprite_tiles": int(sum(bh * bw for _, _, bh, bw in boxes)),
           "view_max": view_max,
           "line_max": int(line_n.max()) if boxes else 0,
           "line_px_max": int(line_px.max()) if boxes else 0}
    out["fits"] = (out["view_max"] <= SPRITES_SCREEN
                   and out["line_max"] <= SPRITES_LINE
                   and out["line_px_max"] <= SPRITE_PX_LINE)
    return out


def highlight_note(hs):
    """One line for logs and reports."""
    if not hs or not hs["sprites"]:
        return "highlight: no tile gains enough to be worth a sprite"
    lim = (f"limits {SPRITES_SCREEN}/screen, {SPRITES_LINE}/line, "
           f"{SPRITE_PX_LINE} px/line")
    return (f"highlight sprites: {hs['sprites']} ({hs['sprite_tiles']} tiles of VRAM) "
            f"· worst view {hs['view_max']} · worst line {hs['line_max']} sprites / "
            f"{hs['line_px_max']} px · {'FITS' if hs['fits'] else 'DOES NOT FIT'} "
            f"({lim})")


def vdp_effects(rgb, idx, tile_pal, pals, painted, mode, shadow_mask=None, force=None,
                rows=None):
    """Per tile: normal brightness, or let the VDP darken it (shadow).

    Shadow is free: it is the tile priority bit, and the S/H circuit halves the
    channel values of a low priority tile. So a tile that is too bright for its
    palette can be darkened by the hardware instead of costing a colour. The
    tile keeps its palette; only the priority changes.

    Highlight cannot be done per tile in a plane: on hardware it needs a sprite
    pixel of PAL3 index 14 over the area. So it is measured, not applied: the
    tool reports how many tiles would gain and how much, and paints the preview
    of that best case.
    """
    h, w = rgb.shape[:2]
    nh, nw = h // 8, w // 8
    if rows is None:        # v2.19: given when two planes make the picture
        rows = np.repeat(np.repeat(tile_pal, 8, 0), 8, 1)

    # the tile picks by what the eye sees: compare 4x4 block averages, not the
    # single pixel, so dithering and a slightly darker tile are judged fairly
    h4, w4 = (h // 4) * 4, (w // 4) * 4
    ref4 = rgb[:h4, :w4].reshape(h4 // 4, 4, w4 // 4, 4, 3).mean(axis=(1, 3))
    lab_ref4 = rgb_to_lab(ref4.reshape(-1, 3))

    def dmap(img):
        im4 = img[:h4, :w4].reshape(h4 // 4, 4, w4 // 4, 4, 3).mean(axis=(1, 3))
        d = np.sqrt(((lab_ref4 - rgb_to_lab(im4.reshape(-1, 3))) ** 2).sum(1))
        return d.reshape(nh, 2, nw, 2).mean(axis=(1, 3))

    dn = dmap(painted)
    out = painted
    mask = shadow_mask
    if mode in ("shadow", "both") and shadow_mask is None:
        escuro = np.asarray([shadow_palette(p) for p in pals], np.uint8)
        dark = escuro[rows, idx]
        ds = dmap(dark)
        mask = _forced(ds < dn, force)
        out = painted.copy()
        sel = mask.repeat(8, 0).repeat(8, 1)
        out[sel] = dark[sel]

    hl_tiles, hl_gain, hl_img, win = 0, 0.0, None, None
    if mode in ("highlight", "both"):
        claro = np.asarray([highlight_palette(p) for p in pals], np.uint8)
        light = claro[rows, idx]
        if mask is not None and np.any(mask):
            # a highlight sprite over a SHADOW pixel does not brighten it: the
            # two cancel and the pixel shows its normal colour (v2.4 used the
            # full highlight there, so the estimate was too optimistic)
            normal = np.asarray(pals, np.uint8)[rows, idx]
            sm8 = np.repeat(np.repeat(np.asarray(mask, bool), 8, 0), 8, 1)
            light = np.where(sm8[..., None], normal, light)
        cur = dmap(out)
        dh = dmap(light)
        # only tiles that clearly gain are worth a sprite
        win = dh < cur - HL_MIN_GAIN
        hl_tiles = int(win.sum())
        hl_gain = float((cur[win] - dh[win]).mean()) if hl_tiles else 0.0
        hl_img = out.copy()
        sel = win.repeat(8, 0).repeat(8, 1)
        hl_img[sel] = light[sel]
        hole = idx == 0
        hl_img[hole] = out[hole]   # backdrop pixels: the sprite pixel is clear
    return out, mask, hl_tiles, hl_gain, hl_img, win


def reduce_for_cap(idx, pals, tile_pal, resp, vq, seed=0):
    """Apply the tile cap (per view or per image). pals are the palettes that
    tile_pal indexes (the effective ones when shadow is planned)."""
    h, w = idx.shape
    uniq, tilemap = dedup(to_tiles(idx))
    if vq is not None:
        if resp.get("cap_scope", "image") == "view":
            if vq < max_window_tiles(idx):
                if resp.get("sprite"):
                    idx, tile_pal = reduce_tiles_windows_local(
                        idx, pals, tile_pal, vq, seed)
                else:
                    idx, tile_pal = reduce_tiles_windows(idx, pals, tile_pal, vq, seed)
                uniq, tilemap = dedup(to_tiles(idx))
        elif vq < len(uniq):
            idx, tile_pal = reduce_tiles(idx, pals, tile_pal, vq, seed)
            uniq, tilemap = dedup(to_tiles(idx))
    rec = rebuild(uniq, tilemap, h, w)
    assert np.array_equal(rec, idx), "tile rebuild does not match"
    peak = window_peak_of(idx)
    if (vq is not None and resp.get("cap_scope", "image") == "view"
            and peak[0] > vq):
        raise SystemExit(f"internal error: worst view has {peak[0]} tiles, "
                         f"above the cap {vq}")
    return idx, tile_pal, uniq, tilemap, rec, peak


def backdrop_shown(pals, rec, shadow_mask):
    """Colour of the index-0 pixels: CRAM colour 0, and with shadow/highlight
    on a low priority tile shows it at half brightness too (v2.3 painted it at
    full brightness in the preview and the metric)."""
    key = np.asarray(pals[0][0], np.uint8)
    hole = rec == 0
    out = np.repeat(key[None], int(hole.sum()), 0)
    if shadow_mask is not None and np.any(shadow_mask):
        dark = np.repeat(np.repeat(np.asarray(shadow_mask, bool), 8, 0), 8, 1)[hole]
        out[dark] = shadow_palette(key.reshape(1, 3))[0]
    return out


def metric_keep(rgb, resp, shadow_mask=None):
    """Pixels the dE counts: everything but the backdrop of the SOURCE. On a
    shadow tile the backdrop is shown darkened, so there it does count."""
    if resp.get("key") is None:
        return np.ones(rgb.shape[:2], bool)
    bm = backdrop_mask(rgb, resp)
    if shadow_mask is not None and np.any(shadow_mask):
        bm = bm & ~np.repeat(np.repeat(np.asarray(shadow_mask, bool), 8, 0), 8, 1)
    return ~bm


def build(rgb, pals, resp, vq=None, seed=0):
    """Rebuild the image from tiles, each tile on the palette it picked."""
    h, w = rgb.shape[:2]
    idx, tile_pal, _ = assign_palettes(rgb, pals, resp)
    idx, tile_pal, uniq, tilemap, rec, peak = reduce_for_cap(
        idx, eff_pals(pals, resp), tile_pal, resp, vq, seed)
    eff = np.asarray(eff_pals(pals, resp), np.uint8)
    rows = np.repeat(np.repeat(tile_pal, 8, 0), 8, 1)
    new = eff[rows, rec]
    tile_pal, shadow_mask = split_tile_pal(tile_pal, len(pals))
    hl_tiles, hl_gain, hl_img, hl_win = 0, 0.0, None, None
    mode = resp.get("mode")
    if shadow_mask is not None:
        # shadow already planned with the palettes: only highlight is measured
        if mode == "both":
            _, _, hl_tiles, hl_gain, hl_img, hl_win = vdp_effects(
                rgb, rec, tile_pal, pals, new, "highlight", shadow_mask)
    elif mode in ("shadow", "highlight", "both"):
        new, shadow_mask, hl_tiles, hl_gain, hl_img, hl_win = vdp_effects(
            rgb, rec, tile_pal, pals, new, mode,
            force=region_force(resp, h // 8, w // 8))
    if (rec == 0).any():
        new[rec == 0] = backdrop_shown(pals, rec, shadow_mask)
    # The metric leaves out the backdrop of the SOURCE. v1 left out every pixel
    # that came out as index 0, so art turned into backdrop by the reduction
    # vanished from the average instead of counting as an error.
    keep = metric_keep(rgb, resp, shadow_mask)
    if keep.any():
        m = metrics(rgb[keep], new[keep])
    else:
        m = {"de_mean": 0.0, "de_p95": 0.0, "de_max": 0.0}
    # the dE is always the EXPORTED image; highlight (not exportable on a
    # plane) gets its own best-case number next to it
    hl_sprites, de_hl = None, None
    if hl_img is not None:
        hl_sprites = highlight_sprites(hl_win)
        if keep.any():
            de_hl = metrics(rgb[keep], hl_img[keep])["de_mean"]
    usage = np.bincount(tile_pal.reshape(-1), minlength=len(pals)).tolist()
    jump = None
    if shadow_mask is not None:
        sh_px = np.repeat(np.repeat(np.asarray(shadow_mask, bool), 8, 0), 8, 1)
        jump = normal_shadow_jump(rgb, new, sh_px, ~keep)
    if not uses_dither(resp):
        seen = m["de_mean"]
    else:
        # v1 passed rgb[keep] (a flat list of pixels) to the block average, which
        # then had nothing to average and returned the plain dE: "perceived"
        # always equalled the mean (seen in every sweep.csv row)
        seen = percebido(rgb, new, keep) if keep.any() else 0.0
    return {"idx": idx, "tile_pal": tile_pal, "uniq": uniq, "tilemap": tilemap, "rgb": new,
            "de_perceived": seen, "tiles": len(uniq), "bytes_tiles": int(len(uniq)) * 32,
            "bytes_map": int((h // 8) * (w // 8) * 2),
            "window_tiles": peak[0],
            "window_x0": peak[1] * 8, "window_y0": peak[2] * 8,
            "window_x1": peak[3] * 8, "window_y1": peak[4] * 8,
            "window_count": peak[5],
            "de_mean": m["de_mean"], "de_p95": m["de_p95"], "de_max": m["de_max"],
            "palette_usage": usage, "vq": vq,
            "shadow_mask": shadow_mask, "hl_tiles": hl_tiles, "hl_gain": hl_gain,
            "rgb_hl": hl_img, "hl_sprites": hl_sprites, "de_hl": de_hl,
            "jump": jump}





def palette_options(rgb, pals, resp, target=None):
    """Paint the whole image with each palette: (index, per-pixel error) each.

    Painting every palette over the full image keeps the ordered dither grid
    aligned with the picture, so a tile that changes palette keeps the same
    phase as its neighbours. target (v2.17, uniformity): the colours to aim
    at instead of the source; the backdrop is still found on the source.
    """
    h, w = rgb.shape[:2]
    lab = rgb_to_lab(rgb if target is None else target).reshape(-1, 3)
    base = 1
    mask = None
    if resp.get("key") is not None:
        mask = backdrop_mask(rgb, resp).reshape(-1)
    opts = []
    effs = eff_pals(pals, resp)
    hole_err = None
    if mask is not None and mask.any() and shadow_on(resp):
        # A hole shows the backdrop, and on a shadow tile the VDP shows it at
        # half brightness. v2.4/2.5 scored holes as 0 for every option, so a
        # tile that was mostly backdrop picked shadow on a whim (a star) and
        # turned into a dark block. Now the hole costs what it shows.
        key = np.asarray(pals[0][0], np.uint8).reshape(1, 3)
        src = lab[mask]
        hole_err = []
        for kc in (key, shadow_palette(key)):
            hole_err.append(np.sqrt(((src - rgb_to_lab(kc.astype(np.float64))) ** 2).sum(1)))
    # v2.18: each region paints with its own recipe (one recipe without regions)
    specs = region_specs(resp, h // 8, w // 8)
    for j, pal in enumerate(effs):
        pal = np.asarray(pal, np.uint8)
        i, e, dot = _paint_regions(lab, rgb_to_lab(pal[base:]), (h, w), specs)
        e2 = (e ** 2).reshape(-1)
        if dot is False:
            g2 = e2.copy()          # no dots: the score is the plain error
        else:
            lp = rgb_to_lab(pal[base:])
            grain = DITHER_GRAIN_W * ((lab - lp[i.reshape(-1)]) ** 2).sum(1)
            g2 = e2 + (grain if dot is True else grain * dot.reshape(-1))
        i = i + base
        if mask is not None:
            i.reshape(-1)[mask] = 0
            he = 0.0 if hole_err is None else hole_err[1 if j >= len(pals) else 0]
            e2[mask] = np.asarray(he) ** 2
            g2[mask] = e2[mask]
        opts.append((i, e2.reshape(h, w), g2.reshape(h, w)))
    return opts


# --------------------------------------------------------------------------
# v2.17: uniformity between normal and shadow tiles
# --------------------------------------------------------------------------
# A normal tile shows the even DAC steps (0, 52, 87 ... 255), a shadow tile the
# steps 0..7 (0, 29, 52 ... 130). Each tile took the colour nearest to the
# source on its own grid, so one piece of the drawing that crossed both kinds
# of tile came out in two colours, one on each side (the author saw it on a
# ship: a dark disc half normal, half shadow). The uniformity (0..1, 0 = the
# old way) gives up some fidelity for one colour on both sides. A first pass
# shows where every source colour went; a colour shown in both states has a
# home, the state that shows most of its pixels, and then:
#   - the tiles of the other state pay, in the normal/shadow choice, for the
#     share of their pixels that belong elsewhere, so a piece of the drawing
#     moves whole to one state when its tiles allow it;
#   - the pixels of that colour are aimed, on both sides, at the colour its
#     home shows, and the palettes are fitted to that aim too. A dark colour
#     can then look the same in both states (CRAM c in a normal tile and 2c in
#     a shadow tile: 0, 52, 87 and 116 exist in both grids).
# The first idea, every shared colour aimed at the nearest colour of both
# grids, gave the normal tiles a perfect aim and erased the shadow from a ship
# drawn in shadow tones (29, 70, 101): no longer gradual. Measured by the
# normal/shadow jump: mean dE between the two sides of every source colour
# that is shown in both states.
UNIFORM = 0.0
UNIFORM_HOME_W = 12.0    # dE a tile pays at 100% when all its pixels live elsewhere
UNIFORM_MIN_PX = 4       # pixels a source colour needs in each state to count
_DAC_MIDS = (DAC15[1:] + DAC15[:-1]) / 2.0


def set_uniform(u):
    """Uniformity between normal and shadow tiles, 0..1 (0 = off)."""
    global UNIFORM
    u = 0.0 if u is None else float(u)
    if not 0.0 <= u <= 1.0:
        raise SystemExit(f"uniformity {u}: use a value from 0 to 1 (0 = off)")
    UNIFORM = u
    return u


def uniform_of(resp):
    """The uniformity a run uses: resp["uniform"], else the global; 0 when the
    shadow is not planned with the palettes (nothing to make uniform)."""
    if not shadow_on(resp):
        return 0.0
    u = resp.get("uniform")
    return float(UNIFORM if u is None else u)


def source_keys(rgb):
    """A key per pixel: its source colour, each channel on the nearest of the
    15 DAC steps (3375 keys)."""
    q = np.searchsorted(_DAC_MIDS, np.asarray(rgb, np.float64))
    return (q[..., 0] * 225 + q[..., 1] * 15 + q[..., 2]).astype(np.int64)


def _both_states(keys, shadow_px, valid):
    k = keys.reshape(-1)
    s = np.asarray(shadow_px).reshape(-1)
    v = valid.reshape(-1)
    cs = np.bincount(k[v & s], minlength=3375)
    cn = np.bincount(k[v & ~s], minlength=3375)
    return cn, cs, (cn >= UNIFORM_MIN_PX) & (cs >= UNIFORM_MIN_PX)


def uniform_plan(rgb, shown, shadow_px, u, hole=None):
    """What the uniformity asks of the second pass, from the first one.

    Returns (target, home) or None when no source colour is in both states:
    target, the colours to aim at (every colour shown in both states pulled
    by u toward what its home state shows); home, (cost if shadow, cost if
    normal) per tile for shadow_choice.
    """
    if u <= 0:
        return None
    rgb = np.asarray(rgb, np.float64)
    h, w = rgb.shape[:2]
    nh, nw = h // 8, w // 8
    keys = source_keys(rgb)
    valid = np.ones((h, w), bool) if hole is None else ~np.asarray(hole).reshape(h, w)
    cn, cs, both = _both_states(keys, shadow_px, valid)
    if not both.any():
        return None
    k = keys.reshape(-1)
    v = valid.reshape(-1)
    s = np.asarray(shadow_px).reshape(-1)
    src = rgb.reshape(-1, 3)
    shw = np.asarray(shown, np.float64).reshape(-1, 3)
    home_s = cs > cn
    side = np.where(home_s[k], s, ~s) & v          # the pixels on their home side
    cnt = np.maximum(np.bincount(k[side], minlength=3375), 1)
    ref = np.stack([np.bincount(k[side], shw[side, c], minlength=3375) for c in range(3)],
                   1) / cnt[:, None]
    out = src.copy()
    sel = v & both[k]
    out[sel] = (1.0 - u) * src[sel] + u * ref[k[sel]]
    # share of every tile's pixels whose colour lives in the other state
    away_n = (sel & home_s[k]).reshape(h, w)[:nh * 8, :nw * 8]     # costs a normal tile
    away_s = (sel & ~home_s[k]).reshape(h, w)[:nh * 8, :nw * 8]    # costs a shadow tile
    pen_n = away_n.reshape(nh, 8, nw, 8).mean(axis=(1, 3)) * UNIFORM_HOME_W * u
    pen_s = away_s.reshape(nh, 8, nw, 8).mean(axis=(1, 3)) * UNIFORM_HOME_W * u
    return out.reshape(h, w, 3), (pen_s, pen_n)


def normal_shadow_jump(rgb, shown, shadow_px, hole=None):
    """(jump, share): mean dE between the normal and the shadow side of every
    source colour shown in both states (weighted by its smaller side), and the
    share of the picture on those smaller sides. None without shadow tiles."""
    if shadow_px is None or not np.any(shadow_px):
        return None
    h, w = rgb.shape[:2]
    keys = source_keys(rgb)
    valid = np.ones((h, w), bool) if hole is None else ~np.asarray(hole).reshape(h, w)
    cn, cs, both = _both_states(keys, shadow_px, valid)
    if not both.any():
        return (0.0, 0.0)
    k = keys.reshape(-1)
    v = valid.reshape(-1)
    s = np.asarray(shadow_px).reshape(-1)
    lab = true_lab(np.asarray(shown, np.float64).reshape(-1, 3))
    sides = []
    for m, c in ((v & ~s, cn), (v & s, cs)):
        sides.append(np.stack([np.bincount(k[m], lab[m, j], minlength=3375)
                               for j in range(3)], 1) / np.maximum(c, 1)[:, None])
    d = np.sqrt(((sides[0] - sides[1]) ** 2).sum(1))[both]
    wt = np.minimum(cn, cs)[both].astype(np.float64)
    return (float((d * wt).sum() / wt.sum()), float(wt.sum() / max(1, int(v.sum()))))


# --------------------------------------------------------------------------
# v2.18: regions - parts of the picture converted with their own recipe
# --------------------------------------------------------------------------
# The author marks parts of the picture in the Regions window (the sky, the
# ground, a building) and gives each one its own recipe: another dither, dot
# strength or solid/dots preference, and a shadow rule (never shadow, always
# shadow). The rest of the picture follows the sweep. A region is a set of
# tiles (the palette and the priority live in the map entry, per tile), so
# every tile follows ONE recipe. The palettes are still shared by the whole
# picture: the regions compete for the same colours.
# The marks are kept in <image>.regions.json, next to the image, at the size
# of the source; the sweep scales and pads them with the picture and gives
# each tile the region that holds most of its pixels.
REGION_FORMAT = "md-regions"
REGION_MAX = 8
REGION_SHADOW = ("free", "never", "always")


def regions_path_for(source):
    """Where the Regions window keeps the marks of an image."""
    return os.path.splitext(source)[0] + ".regions.json"


def region_recipe(d):
    """A checked recipe. None in a field means: the same as the sweep."""
    def same(v):
        return None if v in (None, "", "same") else v
    dith = same(d.get("dithering"))
    if dith is not None and dith not in DITHERS:
        raise SystemExit(f"region {d.get('name')!r}: unknown dither {dith!r}")
    st = same(d.get("dither_strength"))
    if st is not None:
        try:
            st = strength_text(st)
        except SystemExit:
            raise SystemExit(f"region {d.get('name')!r}: unknown dot strength {st!r}")
    so = same(d.get("solid"))
    if so is not None:
        so = float(so)
        if not 0.0 <= so <= 1.0:
            raise SystemExit(f"region {d.get('name')!r}: solid vs dots {so}: use 0 to 1")
    sh = same(d.get("shadow")) or "free"
    if sh not in REGION_SHADOW:
        raise SystemExit(f"region {d.get('name')!r}: shadow {sh!r}: use "
                         + ", ".join(REGION_SHADOW))
    se = same(d.get("second"))
    if se is not None:
        se = float(se)
        if not 0.0 <= se <= 1.0:
            raise SystemExit(f"region {d.get('name')!r}: second plane {se}: use 0 to 1")
    return {"name": str(d.get("name") or "region"), "color": str(d.get("color") or "#ff3030"),
            "dithering": dith, "dither_strength": st, "solid": so, "shadow": sh,
            "second": se}


def save_regions(path, mask, recipes):
    """mask: one region number per source pixel (0 = not marked)."""
    mask = np.ascontiguousarray(mask, np.uint8)
    if len(recipes) > REGION_MAX:
        raise SystemExit(f"at most {REGION_MAX} regions")
    data = {"format": REGION_FORMAT, "version": 1,
            "width": int(mask.shape[1]), "height": int(mask.shape[0]),
            "regions": [region_recipe(r) for r in recipes],
            "mask": base64.b64encode(zlib.compress(mask.tobytes(), 9)).decode("ascii")}
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def load_regions(path):
    """{"mask", "recipes", "path"} of a .regions.json file."""
    try:
        with open(path, encoding="utf-8") as f:
            j = json.load(f)
    except (OSError, ValueError) as exc:
        raise SystemExit(f"regions file {path}: {exc}")
    if not isinstance(j, dict) or j.get("format") != REGION_FORMAT:
        raise SystemExit(f"{path} is not a regions file of this tool")
    w, h = int(j["width"]), int(j["height"])
    try:
        mask = np.frombuffer(zlib.decompress(base64.b64decode(j["mask"])), np.uint8)
        mask = mask.reshape(h, w).copy()
    except Exception as exc:
        raise SystemExit(f"regions file {path}: damaged marks ({exc})")
    recipes = [region_recipe(r) for r in j.get("regions") or []]
    if mask.size and int(mask.max()) > len(recipes):
        raise SystemExit(f"regions file {path}: a mark has no region")
    return {"mask": mask, "recipes": recipes, "path": os.path.abspath(path)}


def mask_resize(mask, shape):
    """The marks at another picture size (nearest: no region is invented)."""
    h, w = shape[:2]
    if mask.shape == (h, w):
        return mask
    return np.asarray(Image.fromarray(np.ascontiguousarray(mask, np.uint8)).resize(
        (w, h), Image.NEAREST), np.uint8)


def mask_pad(mask, shape):
    """The marks of a picture padded at the bottom/right (pad8): not marked."""
    h, w = shape[:2]
    if mask.shape == (h, w):
        return mask
    out = np.zeros((h, w), np.uint8)
    out[:min(h, mask.shape[0]), :min(w, mask.shape[1])] = mask[:h, :w]
    return out


def region_tiles(mask):
    """Per 8x8 tile, the region that holds most of its pixels (a tie goes to
    the lower number, 0 = not marked)."""
    h, w = mask.shape
    nh, nw = h // 8, w // 8
    t = mask[:nh * 8, :nw * 8].reshape(nh, 8, nw, 8).transpose(0, 2, 1, 3).reshape(nh, nw, 64)
    k = int(t.max()) + 1 if t.size else 1
    counts = np.stack([(t == r).sum(2) for r in range(k)])
    return counts.argmax(0).astype(np.uint8)


def region_resp(mask, recipes):
    """What a run carries: the region of every tile and the recipes."""
    tiles = region_tiles(mask)
    return {"tiles": tiles, "recipes": [region_recipe(r) for r in recipes]}


def _regions(resp, nh, nw):
    reg = resp.get("regions")
    if not reg:
        return None
    tiles = np.asarray(reg["tiles"])
    if tiles.shape != (nh, nw):
        raise SystemExit(f"internal error: regions of {tiles.shape[1]}x{tiles.shape[0]} "
                         f"tiles on a picture of {nw}x{nh} tiles")
    return tiles, reg["recipes"]


def region_specs(resp, nh, nw):
    """The paint recipes of a run: [(dither, strength, solid, tile mask)].
    Without regions one, the run's own, with mask None (every tile). solid
    None = the global preference."""
    base = (resp["dithering"], resp.get("dither_strength", DITHER_DEFAULT), None)
    reg = _regions(resp, nh, nw)
    if reg is None:
        return [base + (None,)]
    tiles, recipes = reg
    groups = {}
    for r in range(len(recipes) + 1):
        sel = tiles == r
        if not sel.any():
            continue
        if r == 0:
            key = base
        else:
            rc = recipes[r - 1]
            key = (rc["dithering"] or base[0], rc["dither_strength"] or base[1],
                   rc["solid"])
        if key[0] == "none":
            key = ("none", base[1], None)     # no dots: strength and solid do nothing
        groups[key] = groups[key] | sel if key in groups else sel
    if len(groups) == 1:
        return [next(iter(groups)) + (None,)]
    return [k + (m,) for k, m in groups.items()]


def region_force(resp, nh, nw):
    """Per tile: -1 free, 0 never shadow, 1 always shadow; None = all free."""
    reg = _regions(resp, nh, nw)
    if reg is None:
        return None
    tiles, recipes = reg
    f = np.full((nh, nw), -1, np.int8)
    for r, rc in enumerate(recipes, 1):
        if rc["shadow"] == "never":
            f[tiles == r] = 0
        elif rc["shadow"] == "always":
            f[tiles == r] = 1
    return f if (f >= 0).any() else None


def uses_dither(resp):
    """True when some tile of the run is dithered (a strength of 0% draws no dots)."""
    base_st = resp.get("dither_strength", DITHER_DEFAULT)
    if resp.get("dithering", "none") != "none" and strength_pct(base_st) > 0:
        return True
    reg = resp.get("regions")
    if not reg:
        return False
    tiles = np.asarray(reg["tiles"])
    return any((rc["dithering"] or resp.get("dithering", "none")) != "none"
               and strength_pct(rc.get("dither_strength") or base_st) > 0
               and (tiles == r).any()
               for r, rc in enumerate(reg["recipes"], 1))


def region_summary(recipes):
    """One line per region: what it changes."""
    out = []
    for rc in recipes:
        bits = []
        if rc["dithering"]:
            bits.append(f"dither {rc['dithering']}")
        if rc["dither_strength"]:
            bits.append(f"dots {rc['dither_strength']}")
        if rc["solid"] is not None:
            bits.append(f"solid vs dots {rc['solid'] * 100:.0f}%")
        if rc["shadow"] == "never":
            bits.append("never shadow")
        elif rc["shadow"] == "always":
            bits.append("always shadow")
        if rc.get("second") is not None:
            bits.append("one plane" if rc["second"] == 0 else
                        f"second plane {rc['second'] * 100:.0f}%")
        out.append(f"{rc['name']}: " + (", ".join(bits) if bits else "same as the sweep"))
    return out


def _paint_with(lab, lab_pal, shape, mode, strength, solid):
    """_paint_lab_err with its own solid/dots preference (None = global)."""
    if solid is None or mode == "none":
        return _paint_lab_err(lab, lab_pal, shape, mode, strength)
    global SOLID_PREF
    old = SOLID_PREF
    SOLID_PREF = float(solid)
    try:
        return _paint_lab_err(lab, lab_pal, shape, mode, strength)
    finally:
        SOLID_PREF = old


def _paint_regions(lab, lab_pal, shape, specs):
    """Paint with each recipe where it applies: (index, error, dotted).
    A recipe paints the box around its tiles, started on a multiple of 16 px
    so every ordered pattern keeps the phase of the whole picture."""
    if len(specs) == 1 and specs[0][3] is None:
        d, s, so, _ = specs[0]
        i, e = _paint_with(lab, lab_pal, shape, d, s, so)
        return i, e, d != "none"
    h, w = shape
    lab3 = lab.reshape(h, w, 3)
    i_out = np.zeros((h, w), np.int64)
    e_out = np.zeros((h, w), np.float64)
    dot = np.zeros((h, w), bool)
    for d, s, so, tm in specs:
        ys, xs = np.nonzero(tm)
        y0, y1 = (int(ys.min()) * 8) // 16 * 16, (int(ys.max()) + 1) * 8
        x0, x1 = (int(xs.min()) * 8) // 16 * 16, (int(xs.max()) + 1) * 8
        sub = np.ascontiguousarray(lab3[y0:y1, x0:x1]).reshape(-1, 3)
        ii, ee = _paint_with(sub, lab_pal, (y1 - y0, x1 - x0), d, s, so)
        px = np.repeat(np.repeat(tm, 8, 0), 8, 1)[y0:y1, x0:x1]
        i_out[y0:y1, x0:x1][px] = np.asarray(ii).reshape(y1 - y0, x1 - x0)[px]
        e_out[y0:y1, x0:x1][px] = np.asarray(ee).reshape(y1 - y0, x1 - x0)[px]
        dot[y0:y1, x0:x1][px] = d != "none"
    return i_out, e_out, dot


def _px_shadow(tile_pal, n):
    return np.repeat(np.repeat(np.asarray(tile_pal) >= n, 8, 0), 8, 1)


SHADOW_MIN_GAIN = 0.75   # dE (tile RMS) shadow must win by to be taken
SHADOW_NEIGH_W = 3.0     # dE per 4-neighbour in the other state, flat areas
SHADOW_FLAT_MARGIN = 2.0  # extra dE shadow must win by on a flat tile
SHADOW_FLAT_STD = 8.0    # source tile Lab std where a tile counts as flat


def _forced(st, force):
    """v2.18: the regions that never or always take shadow."""
    if force is None:
        return st
    return np.where(force >= 0, force == 1, st)


def force_states(tile_pal, block, n, force):
    """Effective tile palettes that obey the region shadow rules: the best
    palette of the state the rule asks for."""
    if force is None:
        return tile_pal
    tp = np.asarray(tile_pal).astype(np.int64)
    bn = block[:n].argmin(0)
    bs = block[n:].argmin(0) + n
    tp = np.where((force == 0) & (tp >= n), bn, tp)
    tp = np.where((force == 1) & (tp < n), bs, tp)
    return tp.astype(np.uint8)


def shadow_choice(rgb, block, n, score=None, home=None, force=None):
    """Normal or shadow per tile, with a margin and neighbour coherence.

    The plain argmin let every tile pick on its own: on a smooth sky the
    normal and the shadowed tone often tie within a fraction of a dE but with
    different hues, so near-ties flipped tile by tile into a visible 8x8
    mosaic that the per-pixel mean did not punish. Now shadow must win by
    SHADOW_MIN_GAIN, and a few passes charge SHADOW_NEIGH_W for every
    neighbour in the other state, scaled by how flat the source tile is (on
    detail, edges between tiles are not visible and the cost fades).
    home (v2.17, uniformity): (cost if shadow, cost if normal) per tile, for
    the pixels whose source colour lives mostly in the other state.
    force (v2.18, regions): per tile -1 free, 0 never shadow, 1 always.
    Returns effective tile palettes (0..n-1 normal, n..2n-1 shadow).
    """
    h, w = rgb.shape[:2]
    nh, nw = h // 8, w // 8
    rm = np.sqrt(np.maximum(block, 0.0))
    bn = rm[:n].argmin(0)
    bs = rm[n:].argmin(0) + n
    iy, ix = np.arange(nh)[:, None], np.arange(nw)[None, :]
    # the state is judged on the grain-aware score (v2.10), the palette
    # inside each state on the plain dither error
    sc = rm if score is None else np.sqrt(np.maximum(score, 0.0))
    en, es = sc[bn, iy, ix], sc[bs, iy, ix]
    lab = rgb_to_lab(rgb[:nh * 8, :nw * 8].reshape(-1, 3).astype(np.float64))
    lab = lab.reshape(nh, 8, nw, 8, 3).transpose(0, 2, 1, 3, 4).reshape(nh, nw, 64, 3)
    std = lab.std(axis=2).mean(axis=2)
    flat = np.clip(1.0 - std / SHADOW_FLAT_STD, 0.0, 1.0)
    margin = SHADOW_MIN_GAIN + SHADOW_FLAT_MARGIN * flat
    if home is not None:
        en = en + home[1]
        es = es + home[0]
    nw_ = SHADOW_NEIGH_W * flat
    st = _forced(es < en - margin, force)
    nb_tot = np.zeros((nh, nw))
    nb_tot[1:] += 1
    nb_tot[:-1] += 1
    nb_tot[:, 1:] += 1
    nb_tot[:, :-1] += 1
    for _ in range(6):
        f = st.astype(np.float64)
        nb = np.zeros((nh, nw))
        nb[1:] += f[:-1]
        nb[:-1] += f[1:]
        nb[:, 1:] += f[:, :-1]
        nb[:, :-1] += f[:, 1:]
        cost_s = es + nw_ * (nb_tot - nb)
        cost_n = en + nw_ * nb
        new = _forced(cost_s < cost_n - margin, force)
        if np.array_equal(new, st):
            break
        st = new
    return np.where(st, bs, bn).astype(np.uint8)


SEAM_W = 1.0       # weight of the extra tone jump at a tile edge (smooth areas)
SEAM_TOL = 1.0     # dE of extra jump that is ignored
SEAM_SLACK = 2.5   # an option may cost up to this much more own error (dE)


def _strips4(lab, nh, nw, k=3):
    t = lab[:nh * 8, :nw * 8].reshape(nh, 8, nw, 8, 3).transpose(0, 2, 1, 3, 4)
    return np.stack([t[:, :, :k].mean((2, 3)), t[:, :, -k:].mean((2, 3)),
                     t[:, :, :, :k].mean((2, 3)), t[:, :, :, -k:].mean((2, 3))], 2)


def smooth_seams(rgb, block, n, tile_pal, shown):
    """Soften the borders that shadow regions draw on smooth areas.

    Measured on a dark sky (4 palettes): at the border of a shadow region the
    result jumped 8-10 dE where the source changes 4 - each side was only a
    few dE off, but in opposite directions (the shadow a bit darker, the
    normal tile a bit lighter), so the step doubled and the 8x8 staircase
    showed. Here every tile next to a border between normal and shadow, on a
    smooth part of the source, may switch to any option (any palette, normal
    or shadowed) whose own error is at most SEAM_SLACK worse, when that cuts
    the jump to its 4 neighbours beyond what the source has. The rest of the
    image is untouched. Red-black passes, so neighbours settle together.
    """
    h, w = rgb.shape[:2]
    nh, nw = h // 8, w // 8
    m = len(shown)
    rm = np.sqrt(np.maximum(block, 0.0))
    src_lab = rgb_to_lab(rgb.reshape(-1, 3).astype(np.float64)).reshape(h, w, 3)
    lab_t = src_lab[:nh * 8, :nw * 8].reshape(nh, 8, nw, 8, 3).transpose(0, 2, 1, 3, 4)
    flat = np.clip(1.0 - lab_t.reshape(nh, nw, 64, 3).std(axis=2).mean(axis=2)
                   / SHADOW_FLAT_STD, 0.0, 1.0)
    S = _strips4(src_lab, nh, nw)
    O = np.stack([_strips4(rgb_to_lab(np.asarray(x, np.float64).reshape(-1, 3))
                           .reshape(h, w, 3), nh, nw) for x in shown])   # (m,nh,nw,4,3)
    iy, ix = np.arange(nh)[:, None], np.arange(nw)[None, :]
    tp = np.asarray(tile_pal).astype(np.int64)
    best_own = rm.min(0)

    def jump(a, b):
        return np.sqrt(((a - b) ** 2).sum(-1))

    # source jumps across each side (0 where there is no neighbour)
    s_r = np.zeros((nh, nw)); s_r[:, :-1] = jump(S[:, :-1, 3], S[:, 1:, 2])
    s_l = np.zeros((nh, nw)); s_l[:, 1:] = s_r[:, :-1]
    s_b = np.zeros((nh, nw)); s_b[:-1] = jump(S[:-1, :, 1], S[1:, :, 0])
    s_t = np.zeros((nh, nw)); s_t[1:] = s_b[:-1]
    sides = ((3, 2, (0, 1), s_r), (2, 3, (0, -1), s_l), (1, 0, (1, 0), s_b), (0, 1, (-1, 0), s_t))
    parity = (iy + ix) % 2
    for _ in range(6):
        shadow = tp >= n
        border = np.zeros((nh, nw), bool)
        border[:, :-1] |= shadow[:, :-1] != shadow[:, 1:]
        border[:, 1:] |= shadow[:, 1:] != shadow[:, :-1]
        border[:-1] |= shadow[:-1] != shadow[1:]
        border[1:] |= shadow[1:] != shadow[:-1]
        cand = border & (flat > 0.3)
        if not cand.any():
            break
        changed = False
        for p in (0, 1):
            cost = np.empty((m, nh, nw))
            for j in range(m):
                c = rm[j] + 0.0
                for mine, theirs, (dy, dx), sj in sides:
                    nb = np.roll(np.roll(tp, -dy, 0), -dx, 1)
                    nbs = O[nb, np.roll(np.roll(np.broadcast_to(iy, (nh, nw)), -dy, 0), -dx, 1),
                            np.roll(np.roll(np.broadcast_to(ix, (nh, nw)), -dy, 0), -dx, 1), theirs]
                    ex = np.maximum(0.0, jump(O[j, :, :, mine], nbs) - sj - SEAM_TOL)
                    valid = np.ones((nh, nw), bool)
                    if dy == 1:
                        valid[-1] = False
                    if dy == -1:
                        valid[0] = False
                    if dx == 1:
                        valid[:, -1] = False
                    if dx == -1:
                        valid[:, 0] = False
                    c = c + SEAM_W * flat * np.where(valid, ex, 0.0)
                c = np.where(rm[j] <= best_own + SEAM_SLACK, c, np.inf)
                cost[j] = c
            new = cost.argmin(0)
            upd = cand & (parity == p)
            if np.any(new[upd] != tp[upd]):
                changed = True
                tp = np.where(upd, new, tp)
        if not changed:
            break
    return tp.astype(np.uint8)


CONTOUR_EDGE = 8.0      # dE between neighbour pixels that draws a contour
CONTOUR_MIN_PX = 512    # pixels of a flat patch worth keeping whole (8 tiles)
CONTOUR_SPREAD = 5.0    # mean dE from its own mean colour: flat, not gradient
CONTOUR_MIN_IN = 4      # pixels of the patch a tile must hold to count
CONTOUR_DARK = 0.95     # share of the patch in the shadow range: goes shadow
_CONTOUR_CACHE = {}


def contour_objects(rgb):
    """Flat patches of the source ringed by a sharp contour, as tile masks.

    A patch is a connected area whose neighbour pixels differ by less than
    CONTOUR_EDGE and whose colour stays within CONTOUR_SPREAD of its mean (a
    door, a window, a flat rock face; not a sky gradient, not texture).
    Returns [(tiles, dark)], tiles a (nh, nw) mask of the tiles it touches,
    dark when the shadow range can draw it. Cached per image.
    """
    import hashlib
    from scipy import ndimage
    a = np.ascontiguousarray(rgb)
    # the patches depend on how colours are measured: keyed by it too
    key = (a.shape, hashlib.blake2b(a.tobytes(), digest_size=16).hexdigest(),
           COLOR_SPACE, COLOR_WEIGHT, GREY_MODE)
    if key in _CONTOUR_CACHE:
        return _CONTOUR_CACHE[key]
    h, w = a.shape[:2]
    nh, nw = h // 8, w // 8
    lab = rgb_to_lab(a.reshape(-1, 3).astype(np.float64)).reshape(h, w, 3)
    g = np.zeros((h, w))
    d = np.sqrt(((lab[:, 1:] - lab[:, :-1]) ** 2).sum(2))
    g[:, 1:] = d
    g[:, :-1] = np.maximum(g[:, :-1], d)
    d = np.sqrt(((lab[1:] - lab[:-1]) ** 2).sum(2))
    g[1:] = np.maximum(g[1:], d)
    g[:-1] = np.maximum(g[:-1], d)
    comps, nc = ndimage.label(g < CONTOUR_EDGE)
    out = []
    if nc:
        ids = np.arange(1, nc + 1)
        size = np.bincount(comps.reshape(-1), minlength=nc + 1)
        mean = np.stack([np.bincount(comps.reshape(-1), lab[..., c].reshape(-1), nc + 1)
                         for c in range(3)], 1) / np.maximum(size, 1)[:, None]
        dev = np.sqrt(((lab - mean[comps]) ** 2).sum(2))
        spread = np.bincount(comps.reshape(-1), dev.reshape(-1), nc + 1) / np.maximum(size, 1)
        darkpx = (a.max(2) <= SHADOW_SEED_MAX).astype(np.float64)
        dark = np.bincount(comps.reshape(-1), darkpx.reshape(-1), nc + 1) / np.maximum(size, 1)
        keep = ids[(size[1:] >= CONTOUR_MIN_PX) & (spread[1:] <= CONTOUR_SPREAD)]
        if len(keep):
            cc = comps[:nh * 8, :nw * 8]
            tile_id = (np.arange(nh)[:, None] * nw + np.arange(nw)[None, :])
            tid = np.repeat(np.repeat(tile_id, 8, 0), 8, 1)
            sel = np.isin(cc, keep)
            pairs = cc[sel].astype(np.int64) * (nh * nw) + tid[sel]
            u, cnt = np.unique(pairs, return_counts=True)
            u, cnt = u[cnt >= CONTOUR_MIN_IN], cnt[cnt >= CONTOUR_MIN_IN]
            comp_of, tile_of = u // (nh * nw), u % (nh * nw)
            order = np.argsort(comp_of, kind="stable")
            comp_of, tile_of = comp_of[order], tile_of[order]
            starts = np.r_[0, np.nonzero(np.diff(comp_of))[0] + 1, len(comp_of)]
            for s0, s1 in zip(starts[:-1], starts[1:]):
                if s1 - s0 < 2:
                    continue
                t = np.zeros(nh * nw, bool)
                t[tile_of[s0:s1]] = True
                out.append((t.reshape(nh, nw), bool(dark[comp_of[s0]] >= CONTOUR_DARK)))
    if len(_CONTOUR_CACHE) > 8:
        _CONTOUR_CACHE.clear()
    _CONTOUR_CACHE[key] = out
    return out


def keep_contours(rgb, block, n, tile_pal):
    """A flat patch ringed by a contour is never split between normal and shadow.

    With one palette and dither, the normal state could imitate a dark door
    (a lighter teal plus dots) about as well as the shadow, so the middle of
    the door went normal while its rim, which also holds the dark wall only
    the shadow reaches, stayed shadow: two tones in 8x8 steps and the arch
    lost its outline (ruins in a canyon). Now every tile a patch
    touches takes one state: shadow when the patch is dark (the shadow draws
    it), otherwise whichever costs less over those tiles. Contour first,
    colour second - the author's call, behind resp["shadow_contour"].
    A dark patch only moves its tiles that are dark as a whole: a tile that
    also holds bright detail keeps its state, since shadow would dim that
    detail (a lit pillar beside a door, the rock round a pit - the pit case
    is settled by clean_shadow_edges, on one solid normal colour).
    """
    objs = contour_objects(rgb)
    if not objs:
        return tile_pal
    seed = shadow_seed_tiles(rgb)
    objs = [(t & seed, True) if dark else (t, False) for t, dark in objs]
    objs = [(t, dark) for t, dark in objs if t.sum() >= 2]
    rm = np.sqrt(np.maximum(block, 0.0))
    bn = rm[:n].argmin(0)
    bs = rm[n:].argmin(0) + n
    iy, ix = np.indices(bn.shape)
    tp = np.asarray(tile_pal).astype(np.int64).copy()
    for _ in range(3):
        moved = False
        for t, dark in objs:
            st = tp[t] >= n
            if st.all() or not st.any():
                continue
            if dark:
                go_shadow = True
            else:
                go_shadow = (rm[bs[t], iy[t], ix[t]].sum() <= rm[bn[t], iy[t], ix[t]].sum())
            tp[t] = (bs if go_shadow else bn)[t]
            moved = True
        if not moved:
            break
    return tp.astype(np.uint8)


CLEAN_MIN_TILES = 16    # shadow region size that is worth cleaning
CLEAN_FLAT = 0.4        # mean flatness of the region (see SHADOW_FLAT_STD)
CLEAN_FORCED = 0.6      # share of its border forced normal by bright detail
CLEAN_DOMINANT = 0.75   # share of its dark pixels on ONE solid normal colour


def clean_shadow_edges(rgb, pals, tile_pal, idx, stack, block, hole=None):
    """Flat dark shadow regions ringed by bright detail go back to normal.

    A tile that holds bright rock and a bit of the dark pit has to stay
    normal (shadow would dim the rock), and the normal palette has no colour
    for the shadowed tone of the pit (DAC steps 1, 3, 5, 7 exist only in
    shadow), so its dark part was dithered: a dotted halo one tile wide around
    the pit (a cave background). Measured, the halo was the more faithful option;
    seen, the author preferred by far the pit and its border on ONE solid
    normal colour, a little darker. So a shadow region that is flat, mostly
    one tone, and whose border is mostly such forced tiles turns normal, and
    its dark pixels and those of the forced border take the solid nearest
    colour of their palette. Smooth gradients (many solid colours) and
    detailed regions keep their shadow.
    """
    from scipy import ndimage
    n = len(pals)
    tp = np.asarray(tile_pal).astype(np.int64)
    st = tp >= n
    if not st.any():
        return tile_pal, idx
    h, w = rgb.shape[:2]
    nh, nw = h // 8, w // 8

    def per_tile(a):
        return a[:nh * 8, :nw * 8].reshape(nh, 8, nw, 8).transpose(0, 2, 1, 3).reshape(nh, nw, 64)

    dark_px = np.asarray(rgb).max(2) <= SHADOW_SEED_MAX
    if hole is not None:
        dark_px = dark_px & ~hole       # backdrop pixels stay index 0
    dark = per_tile(dark_px).mean(2)
    lab_px = rgb_to_lab(np.asarray(rgb).reshape(-1, 3).astype(np.float64)).reshape(h, w, 3)
    lab_t = lab_px[:nh * 8, :nw * 8].reshape(nh, 8, nw, 8, 3).transpose(0, 2, 1, 3, 4)
    std = lab_t.reshape(nh, nw, 64, 3).std(axis=2).mean(axis=2)
    flat = np.clip(1.0 - std / SHADOW_FLAT_STD, 0.0, 1.0)
    # forced normal: some dark pit and at least a couple of bright pixels
    forced = ~st & (dark >= 0.2) & (dark <= 0.97) & (std >= 0.5 * SHADOW_FLAT_STD)
    bn = block[:n].argmin(0)
    comps, nc = ndimage.label(st)
    lab_pals = [rgb_to_lab(np.asarray(p, np.float64)[1:]) for p in pals]
    pal_px = np.repeat(np.repeat(bn, 8, 0), 8, 1)

    def solid(mask_px, pal_of_px):
        """Solid nearest colour (index) of each pixel's palette."""
        ys, xs = np.nonzero(mask_px)
        near = np.zeros(len(ys), np.int64)
        pp = pal_of_px[ys, xs]
        for p in range(n):
            mine = pp == p
            if mine.any():
                near[mine] = dists(lab_px[ys[mine], xs[mine]], lab_pals[p]).argmin(1)
        return ys, xs, near, pp

    def one_tone(comp):
        ys, xs, near, pp = solid(np.repeat(np.repeat(comp, 8, 0), 8, 1) & dark_px, pal_px)
        key = pp * 16 + near
        return len(key) > 0 and np.bincount(key).max() >= CLEAN_DOMINANT * len(key)

    box = np.ones((3, 3), bool)
    clean = np.zeros((nh, nw), bool)
    for c in range(1, nc + 1):
        comp = comps == c
        if comp.sum() < CLEAN_MIN_TILES or flat[comp].mean() < CLEAN_FLAT:
            continue
        ring = ndimage.binary_dilation(comp, box) & ~comp
        if ring.any() and forced[ring].mean() >= CLEAN_FORCED and one_tone(comp):
            clean |= comp
    if not clean.any():
        return tile_pal, idx
    # small shadow islands touching a cleaned region (also on a diagonal) go
    # with it, or they are left as dark specks inside the clean pit
    near_clean = ndimage.binary_dilation(clean, box)
    for c in range(1, nc + 1):
        comp = comps == c
        if not (comp & clean).any() and (comp & near_clean).any() and one_tone(comp):
            clean |= comp
    # the regions turn normal: best normal palette, normal dither for the
    # bright pixels, solid colour for the dark ones; the border (now all
    # normal) gets the solid colour on its dark pixels too
    out_tp = np.where(clean, bn, tp)
    cp = np.repeat(np.repeat(clean, 8, 0), 8, 1)
    out_idx = idx.copy()
    out_idx[cp] = np.take_along_axis(stack[:n], pal_px[None], axis=0)[0][cp]
    ring = ndimage.binary_dilation(clean, box) & ~clean & (out_tp < n)
    paint = (cp | np.repeat(np.repeat(ring, 8, 0), 8, 1)) & dark_px
    ys, xs, near, _ = solid(paint, np.repeat(np.repeat(out_tp, 8, 0), 8, 1))
    out_idx[ys, xs] = near + 1
    return out_tp.astype(np.uint8), out_idx


def assign_palettes(rgb, pals, resp):
    """Every tile picks the palette that paints it with the lowest error.

    The palette bits live in the map entry, so this is exactly what the Mega
    Drive allows: a few palettes in CRAM and every tile free to pick any of
    them - no bands and no geometric restriction.
    """
    return assign_target(rgb, pals, resp)[:3]


def assign_target(rgb, pals, resp):
    """assign_palettes plus the picture aimed at (None = the source; another
    one only with the normal/shadow uniformity)."""
    h, w = rgb.shape[:2]
    u = uniform_of(resp)
    target = None
    idx, tile_pal, err = _assign_once(rgb, pals, resp)
    if u > 0:
        # v2.17: the colours the first pass showed tell which source colours
        # sit in both states; the second pass aims them at one colour
        n = len(pals)
        hole = backdrop_mask(rgb, resp) if resp.get("key") is not None else None
        eff = np.asarray(eff_pals(pals, resp), np.uint8)
        rows = np.repeat(np.repeat(tile_pal, 8, 0), 8, 1)
        plan = uniform_plan(rgb, eff[rows, idx], _px_shadow(tile_pal, n), u, hole)
        if plan is not None:
            idx, tile_pal, _ = _assign_once(rgb, pals, resp, *plan)
            target = plan[0]
            # the error is still measured against the source
            rec = eff[np.repeat(np.repeat(tile_pal, 8, 0), 8, 1), idx]
            e2 = ((rgb_to_lab(rec.reshape(-1, 3).astype(np.float64))
                   - rgb_to_lab(rgb.reshape(-1, 3).astype(np.float64))) ** 2).sum(1)
            if hole is not None:
                e2[hole.reshape(-1)] = 0.0
            err = float(e2.reshape(h // 8, 8, w // 8, 8).mean(axis=(1, 3)).sum())
    return idx, tile_pal, err, target


def _assign_once(rgb, pals, resp, target=None, home=None):
    h, w = rgb.shape[:2]
    nh, nw = h // 8, w // 8
    opts = palette_options(rgb, pals, resp, target)
    stack = np.stack([o[0] for o in opts])
    block = np.stack([o[1].reshape(nh, 8, nw, 8).mean(axis=(1, 3)) for o in opts])
    score = np.stack([o[2].reshape(nh, 8, nw, 8).mean(axis=(1, 3)) for o in opts])
    tile_pal = block.argmin(0).astype(np.uint8)
    force = None
    if shadow_on(resp) and len(block) == 2 * len(pals):
        n = len(pals)
        force = region_force(resp, nh, nw)
        state = shadow_choice(rgb, block, n, score, home, force) >= n
        bn = block[:n].argmin(0)
        bs = block[n:].argmin(0) + n
        tile_pal = np.where(state, bs, bn).astype(np.uint8)
        if not resp.get("shadow_seam_off"):
            effs = np.asarray(eff_pals(pals, resp), np.uint8)
            tile_pal = smooth_seams(rgb, block, n, tile_pal,
                                    [effs[j][stack[j]] for j in range(len(effs))])
        if resp.get("shadow_contour", True):
            tile_pal = keep_contours(rgb, block, n, tile_pal)
        tile_pal = force_states(tile_pal, block, n, force)
    rows =np.repeat(np.repeat(tile_pal, 8, 0), 8, 1)
    idx = np.take_along_axis(stack, rows[None], axis=0)[0]
    if (shadow_on(resp) and len(block) == 2 * len(pals)
            and resp.get("shadow_clean", True)):
        hole = backdrop_mask(rgb, resp) if resp.get("key") is not None else None
        tile_pal, idx = clean_shadow_edges(rgb, pals, tile_pal, idx, stack, block, hole)
        if force is not None:
            # the clean-up may turn an "always shadow" region normal: back
            tp2 = force_states(tile_pal, block, len(pals), force)
            moved = np.repeat(np.repeat(tp2 != tile_pal, 8, 0), 8, 1)
            if moved.any():
                rows2 = np.repeat(np.repeat(tp2, 8, 0), 8, 1)
                idx[moved] = np.take_along_axis(stack, rows2[None], axis=0)[0][moved]
                tile_pal = tp2
    iy = np.arange(nh)[:, None]
    ix = np.arange(nw)[None, :]
    err = float(block[tile_pal, iy, ix].sum())
    return idx, tile_pal, err


def paint_tiles(rgb, pals, resp, tile_pal):
    """Assemble the index image using the palette each tile picked."""
    stack = np.stack([o[0] for o in palette_options(rgb, pals, resp)])
    rows = np.repeat(np.repeat(tile_pal, 8, 0), 8, 1)
    return np.take_along_axis(stack, rows[None], axis=0)[0]


def palettes_for_tiles(rgb, tile_pal, idx, n, resp, seed=0, previous=None, px_weights=None,
                       aim=None):
    """Recompute each palette from the pixels of the tiles that picked it.

    A palette that kept fewer than ~2% of the tiles is re-seeded from the tiles
    the current result gets worst, so an empty cluster does not stay empty and
    the CRAM slot is not wasted. aim: the colours to fit instead
    of the source (the error is still measured on the source).
    """
    h, w = rgb.shape[:2]
    nh, nw = h // 8, w // 8
    k = 15
    mask = None
    if resp.get("key") is not None:
        mask = backdrop_mask(rgb, resp).reshape(-1)
    pick = np.repeat(np.repeat(tile_pal, 8, 0), 8, 1)
    rec = np.asarray(eff_pals(previous, resp), np.uint8)[pick, idx]
    lab = rgb_to_lab(rgb).reshape(-1, 3)
    # the error is measured on what is shown; the palette is fitted to what
    # the CRAM must hold (shadow tiles un-shadowed)
    fit_src = rgb if aim is None else aim
    u = uniform_of(resp)
    if u > 0 and previous is not None:
        # v2.17: the colours aimed at, so the palettes hold the shared ones
        plan = uniform_plan(rgb, rec, _px_shadow(tile_pal, n), u,
                            None if mask is None else mask.reshape(h, w))
        if plan is not None:
            fit_src = plan[0]
    tile_pal, sh = split_tile_pal(tile_pal, n)
    if sh is None:
        lab_fit = lab if fit_src is rgb else rgb_to_lab(fit_src).reshape(-1, 3)
    else:
        lab_fit = rgb_to_lab(shadow_equivalent(fit_src, sh)).reshape(-1, 3)
    err = ((rgb_to_lab(rec.reshape(-1, 3)) - lab) ** 2).sum(1).reshape(h, w)
    if mask is not None:
        err.reshape(-1)[mask] = 0.0
    block = err.reshape(nh, 8, nw, 8).mean(axis=(1, 3))
    order = np.argsort(block, axis=None)[::-1]
    floor = max(4, (nh * nw) // 50)
    out, usage = [], []
    for i in range(n):
        mine = tile_pal == i
        usage.append(int(mine.sum()))
        if mine.sum() < floor:
            take = np.zeros(nh * nw, bool)
            take[order[:max(floor, (nh * nw) // 10)]] = True
            mine = take.reshape(nh, nw)
        hit = np.repeat(np.repeat(mine, 8, 0), 8, 1).reshape(-1)
        if mask is not None:
            hit = hit & ~mask
        if hit.sum() < k * 4:
            out.append(None if previous is None else previous[i])
            continue
        px = lab_fit[hit]
        wx = None if px_weights is None else px_weights[hit]
        pal_x, _ = kmeans_md(px, k, wx, seed + i)
        pal_x = refine_palette(px, pal_x, k, wx, seed + i)
        out.append(finish_palette(px.reshape(-1, 1, 3), pal_x, resp))
    return out, usage


def _weighted_err(rgb, pals, idx, tile_pal, px_weights, resp=None):
    rows = np.repeat(np.repeat(tile_pal, 8, 0), 8, 1)
    rec = np.asarray(eff_pals(pals, resp or {}), np.uint8)[rows, idx]
    d = ((rgb_to_lab(rec.reshape(-1, 3)) - rgb_to_lab(rgb.reshape(-1, 3))) ** 2).sum(1)
    return float((d * px_weights).sum())


def optimize_palettes(rgb, resp, seed=0, weights=None, rounds=3, px_weights=None):
    """Band palettes seed the run, then the tiles take over.

    Every accepted round lowers the total error, so the result is never worse
    than the horizontal-band solution it started from. With px_weights (one
    weight per pixel, the worst-case recipe) the per-tile rounds cluster with
    those weights and accept by the weighted error too; v1 used the weights
    only for the band seed, so B drifted back to A.
    """
    n = int(resp["palettes"])
    bands = bands_of(rgb.shape[0], n)
    pals = palettes_per_band(rgb, resp, bands, weights, seed)
    idx, tile_pal, err = assign_palettes(rgb, pals, resp)
    if px_weights is not None:
        err = _weighted_err(rgb, pals, idx, tile_pal, px_weights, resp)
    if shadow_on(resp) and resp.get("palette_file") is None:
        # second seed: the dark tiles fitted as their un-shadowed colours, so
        # the 15 colours start free of the darks the shadow can draw
        eq = shadow_equivalent(rgb, shadow_seed_tiles(rgb))
        eq = np.clip(np.round(eq), 0, 255).astype(np.uint8)
        pals_s = palettes_per_band(eq, resp, bands, weights, seed)
        idx_s, tp_s, err_s = assign_palettes(rgb, pals_s, resp)
        if px_weights is not None:
            err_s = _weighted_err(rgb, pals_s, idx_s, tp_s, px_weights, resp)
        if err_s < err:
            pals, idx, tile_pal, err = pals_s, idx_s, tp_s, err_s
    best = (err, pals, idx, tile_pal)
    for r in range(rounds):
        cand, _ = palettes_for_tiles(rgb, tile_pal, idx, n, resp, seed + 31 * (r + 1), pals,
                                     px_weights)
        cand = [pals[i] if c is None else c for i, c in enumerate(cand)]
        idx2, tp2, err2 = assign_palettes(rgb, cand, resp)
        if px_weights is not None:
            err2 = _weighted_err(rgb, cand, idx2, tp2, px_weights, resp)
        if err2 < best[0] - 1e-6:
            best = (err2, cand, idx2, tp2)
            pals, tile_pal = cand, tp2
        else:
            break
    # v2.21: the palette search below (learn) is the default; learn=False is
    # the search of v2.20 and before (old sweeps export as they were drawn)
    learn = bool(resp.get("learn", True)) and px_weights is None
    if learn:
        best = learn_palettes(rgb, resp, best, seed, rounds)
    if px_weights is None and second_prices(resp, rgb, n) is not None:
        out = second_palettes(rgb, resp, best[1], seed, rounds)
        if learn:
            pals = learn_order(out[0])
            return (pals,) + tuple(assign_palettes(rgb, pals, resp)[:2])
        return out
    if resp.get("fine") and px_weights is None:
        best = fine_palettes(rgb, resp, best, seed, rounds)
    if learn:
        pals = learn_order(best[1])
        idx, tp, _ = assign_palettes(rgb, pals, resp)
        return pals, idx, tp
    return best[1], best[2], best[3]


FINE_AIMS = ((None, 1.0), ("picture", 1.3), ("tile", 1.6))


def more_contrast(rgb, hole, around, k):
    """The picture with its colours pushed away from the mean of the picture or
    of each tile (backdrop pixels left out of the mean)."""
    f = np.asarray(rgb, np.float64)
    art = (~hole).astype(np.float64)[..., None]
    if around == "tile":
        h, w = hole.shape

        def add(a):
            return a.reshape(h // 8, 8, w // 8, 8, -1).sum(axis=(1, 3))
        m = _up8(add(f * art) / np.maximum(add(art), 1.0))
    else:
        m = (f * art).sum((0, 1)) / max(1.0, art.sum())
    return np.clip(np.round(m + k * (f - m)), 0, 255).astype(np.uint8)


def fine_palettes(rgb, resp, best, seed=0, rounds=3):
    """v2.19 fine palette search, one plane: go on from the usual palettes with
    the colour-by-colour search, then the usual rounds from what it found.

    The search does not see the dots, and dots mix colours: they need colours
    a little more extreme than the picture has. So with a dither it runs three
    times, the last two aimed at more contrast (FINE_AIMS). The best picture
    wins, the usual palettes included: by the error the eye sees with dots, by
    the plain error without them (or when the uniformity counts too)."""
    n = len(best[1])
    dots = uses_dither(resp)
    hole = (backdrop_mask(rgb, resp) if resp.get("key") is not None
            else np.zeros(rgb.shape[:2], bool))

    def run(p):
        idx, tp, err = assign_palettes(rgb, p, resp)
        return err, p, idx, tp

    def score(c):
        if not dots or uniform_of(resp) > 0:
            return c[0]
        shown = np.asarray(eff_pals(c[1], resp), np.uint8)[_up8(np.asarray(c[3])), c[2]]
        return percebido(rgb, shown)
    options = [best]
    for around, k in (FINE_AIMS if dots else FINE_AIMS[:1]):
        aim = more_contrast(rgb, hole, around, k) if around else None
        cur = run(search_palettes(rgb, resp, best[1], seed, aim=aim))
        options.append(cur)
        for r in range(2 * rounds):
            cand, _ = palettes_for_tiles(rgb, cur[3], cur[2], n, resp,
                                         seed + 41 * (r + 1), cur[1])
            new = run([cur[1][i] if c is None else c for i, c in enumerate(cand)])
            if new[0] >= cur[0] - 1e-6:
                break
            cur = new
            options.append(cur)
    return min(options, key=score)


# --------------------------------------------------------------------------
# v2.21: the palette search (resp["learn"], on unless it is False; it was the
# "new search" of the test build). Four ideas taken from a tiled palette
# quantizer, on top of the band seed and the rounds above:
#   1. split seed: one palette for the whole picture, then the palette that
#      errs most is cut in two, until there are n (a second starting point,
#      next to the horizontal bands; the better one goes on)
#   2. swaps: the colour (or the palette) whose loss would cost least is
#      replaced by half of the one that errs most, a few times; the best
#      result seen is kept
#   3. dots: with a dither, the palettes are fitted to a target pushed by what
#      the eye still misses after mixing the dots, judged by that error
#   4. order: palettes in a chain of the most alike, and the colours of each
#      one under the most alike colours of the previous one (same index, same
#      look: easier to edit, and more tiles can share a pattern)
# With learn=False nothing here runs: the results of v2.20 and before.
# --------------------------------------------------------------------------
LEARN_SWAPS = 6          # rounds of swaps
LEARN_WEAK = 0.5         # it goes when losing it costs < this x the worst one
LEARN_AIM_STEPS = 4      # dot-aware fitting rounds
LEARN_SAMPLE = 20000     # pixels sampled per palette for the colour swaps


def _learn_hole(rgb, resp):
    return (backdrop_mask(rgb, resp) if resp.get("key") is not None
            else np.zeros(rgb.shape[:2], bool))


def _learn_run(rgb, resp, pals):
    idx, tp, err = assign_palettes(rgb, pals, resp)
    return err, pals, idx, tp


def _learn_rounds(rgb, resp, cur, seed, rounds):
    """The usual rounds (palettes refitted to their tiles) while they help."""
    n = len(cur[1])
    for r in range(max(1, rounds)):
        cand, _ = palettes_for_tiles(rgb, cur[3], cur[2], n, resp, seed + 53 * (r + 1), cur[1])
        new = _learn_run(rgb, resp, [cur[1][i] if c is None else c for i, c in enumerate(cand)])
        if new[0] >= cur[0] - 1e-6:
            break
        cur = new
    return cur


def _learn_blocks(rgb, pals, resp):
    """Per option (palette, and its shadow when planned): the error of each tile."""
    h, w = rgb.shape[:2]
    return np.stack([o[1].reshape(h // 8, 8, w // 8, 8).mean(axis=(1, 3))
                     for o in palette_options(rgb, pals, resp)])


def _tile_feats(rgb, hole):
    """Mean Lab colour of the art of each tile, and how many art pixels it has."""
    h, w = hole.shape
    lab = rgb_to_lab(rgb).reshape(h, w, 3)
    art = (~hole).astype(np.float64)
    cnt = art.reshape(h // 8, 8, w // 8, 8).sum(axis=(1, 3))
    s = (lab * art[..., None]).reshape(h // 8, 8, w // 8, 8, 3).sum(axis=(1, 3))
    return s / np.maximum(cnt, 1.0)[..., None], cnt


def _split2(feats, cnt, mine):
    """The tiles of mine in two groups: across their main colour axis, then
    two-means. None when they cannot be split."""
    where = np.argwhere(mine)
    if len(where) < 2:
        return None
    pts, w = feats[mine], np.maximum(cnt[mine], 1.0)
    c = pts - np.average(pts, axis=0, weights=w)
    try:
        _, _, vt = np.linalg.svd(c * np.sqrt(w)[:, None], full_matrices=False)
    except np.linalg.LinAlgError:
        return None
    side = c @ vt[0] > 0
    for _ in range(12):
        if side.all() or not side.any():
            return None
        a = np.average(pts[side], axis=0, weights=w[side])
        b = np.average(pts[~side], axis=0, weights=w[~side])
        new = ((pts - a) ** 2).sum(1) < ((pts - b) ** 2).sum(1)
        if (new == side).all():
            break
        side = new
    if side.all() or not side.any():
        return None
    one = np.zeros(mine.shape, bool)
    one[tuple(where[side].T)] = True
    return one, mine & ~one


def _fit_tiles(lab_fit, mine, hole_flat, resp, seed, k=15):
    """A palette for the art pixels of the tiles in mine (None: too few)."""
    hit = _up8(mine).reshape(-1) & ~hole_flat
    if hit.sum() < k * 4:
        return None
    px = lab_fit[hit]
    pal_x, _ = kmeans_md(px, k, None, seed)
    pal_x = refine_palette(px, pal_x, k, None, seed)
    return finish_palette(px.reshape(-1, 1, 3), pal_x, resp)


def _lloyd_md(pts, cent, iterations=8):
    """k-means in Lab from given centres (no fresh start), on the MD grid."""
    w = np.ones(len(pts))
    for _ in range(iterations):
        idx = dists(pts, cent).argmin(1)
        new = cent.copy()
        for j in range(len(cent)):
            m = idx == j
            if m.any():
                new[j] = pts[m].mean(0)
        new = rgb_to_lab(snap_md(lab_to_rgb(new)).astype(np.float64))
        new = _dedupe(new, pts, w)
        done = np.abs(new - cent).max() < 0.4
        cent = new
        if done:
            break
    return snap_md(lab_to_rgb(cent))


def learn_split_seed(rgb, resp, n, seed=0):
    """Idea 1: one palette, then the palette that errs most is cut in two."""
    hole = _learn_hole(rgb, resp)
    feats, cnt = _tile_feats(rgb, hole)
    labf = rgb_to_lab(rgb).reshape(-1, 3)
    hf = hole.reshape(-1)
    art = cnt > 0
    first = _fit_tiles(labf, art, hf, resp, seed) if art.any() else None
    if first is None:
        return None
    pals = [first]
    while len(pals) < n:
        m = len(pals)
        blocks = _learn_blocks(rgb, pals, resp)
        owner = blocks.argmin(0) % m
        best_e = blocks.min(0)
        total = np.array([best_e[(owner == p) & art].sum() for p in range(m)])
        made = None
        for p in np.argsort(total)[::-1]:
            sp = _split2(feats, cnt, (owner == p) & art)
            if sp is None:
                continue
            a = _fit_tiles(labf, sp[0], hf, resp, seed + 7 * m)
            b = _fit_tiles(labf, sp[1], hf, resp, seed + 7 * m + 1)
            if a is not None and b is not None:
                made = (int(p), a, b)
                break
        if made is None:
            return None
        pals[made[0]] = made[1]
        pals.append(made[2])
    return pals


def learn_swap(rgb, resp, best, seed=0, rounds=2):
    """Idea 2: replace what is left over by half of what errs most."""
    n = len(best[1])
    hole = _learn_hole(rgb, resp)
    feats, cnt = _tile_feats(rgb, hole)
    art = cnt > 0
    hf = hole.reshape(-1)
    rnd = np.random.default_rng(seed + 211)
    cur = top = best
    for it in range(LEARN_SWAPS):
        pals = [np.asarray(p, np.uint8).copy() for p in cur[1]]
        blocks = _learn_blocks(rgb, pals, resp)
        nopt = len(blocks)
        owner_opt = blocks.argmin(0)
        owner = owner_opt % n
        best_e = blocks.min(0)
        src = (shadow_equivalent(rgb, owner_opt >= n) if nopt > n else rgb)
        lab_fit = rgb_to_lab(src).reshape(-1, 3)
        changed, fresh = False, set()
        if n > 1:
            total = np.array([best_e[(owner == p) & art].sum() for p in range(n)])
            removed = np.zeros(n)
            for p in range(n):
                m = (owner == p) & art
                if m.any():
                    others = [o for o in range(nopt) if o % n != p]
                    removed[p] = (blocks[others].min(0)[m] - best_e[m]).sum()
            worst, weak = int(total.argmax()), int(removed.argmin())
            if weak != worst and removed[weak] < LEARN_WEAK * total[worst]:
                sp = _split2(feats, cnt, (owner == worst) & art)
                if sp is not None:
                    a = _fit_tiles(lab_fit, sp[0], hf, resp, seed + 97 * it)
                    b = _fit_tiles(lab_fit, sp[1], hf, resp, seed + 97 * it + 1)
                    if a is not None and b is not None:
                        pals[worst], pals[weak] = a, b
                        changed, fresh = True, {worst, weak}
        for p in range(n):
            if p in fresh:
                continue
            m = _up8(owner == p).reshape(-1) & ~hf
            if m.sum() < 60:
                continue
            px = lab_fit[m]
            if len(px) > LEARN_SAMPLE:
                px = px[rnd.choice(len(px), LEARN_SAMPLE, replace=False)]
            cols = rgb_to_lab(np.asarray(pals[p][1:], np.float64))
            if len(cols) < 3:
                continue
            d = dists(px, cols)
            o = np.argsort(d, 1)[:, :2]
            ar = np.arange(len(px))
            d1, d2 = d[ar, o[:, 0]], d[ar, o[:, 1]]
            err_c = np.bincount(o[:, 0], weights=d1, minlength=len(cols))
            rem_c = np.bincount(o[:, 0], weights=d2 - d1, minlength=len(cols))
            wc, bc = int(rem_c.argmin()), int(err_c.argmax())
            if wc == bc or rem_c[wc] >= LEARN_WEAK * err_c[bc]:
                continue
            sel = px[o[:, 0] == bc]
            if len(sel) < 2:
                continue
            c = sel - sel.mean(0)
            try:
                _, _, vt = np.linalg.svd(c, full_matrices=False)
            except np.linalg.LinAlgError:
                continue
            side = c @ vt[0] > 0
            if side.all() or not side.any():
                continue
            cols = cols.copy()
            cols[bc], cols[wc] = sel[side].mean(0), sel[~side].mean(0)
            new = _lloyd_md(px, cols)
            new = refine_palette(px, new, len(cols), None, seed + it)
            pals[p] = finish_palette(px.reshape(-1, 1, 3), new, resp)
            changed = True
        if not changed:
            break
        cur = _learn_rounds(rgb, resp, _learn_run(rgb, resp, pals), seed + 131 * (it + 1),
                            rounds)
        if cur[0] < top[0] - 1e-6:
            top = cur
    return top


def _learn_shown(rgb, resp, c):
    return np.asarray(eff_pals(c[1], resp), np.uint8)[_up8(np.asarray(c[3])), c[2]]


def learn_dots(rgb, resp, best, seed=0):
    """Idea 3: with a dither, the colours are fitted to the dots they make.

    With the dots of the current result held still, the colours that bring
    the picture the eye mixes (blurred, in linear light) closest to the source
    are a least-squares answer: one small linear system. They go on the MD
    grid, the picture is dithered again, and they stay only when the error the
    eye sees drops (a full, half or quarter step, the best of the three).
    Shadow pixels and the backdrop are held as they are."""
    if not uses_dither(resp) or uniform_of(resp) > 0:
        return best
    n = len(best[1])
    keep = ~_learn_hole(rgb, resp)
    if not keep.any():
        return best

    def score(c):
        return percebido(rgb, _learn_shown(rgb, resp, c), keep)
    s_blur = _gauss(_srgb_to_linear(rgb.astype(np.float64)), PERCEIVED_SIGMA)
    cur, cs = best, score(best)
    for _ in range(LEARN_AIM_STEPS):
        shown = _learn_shown(rgb, resp, cur)
        tpe = _up8(np.asarray(cur[3])).astype(np.int64)
        ix = np.asarray(cur[2]).astype(np.int64)
        free = (tpe < n) & (ix > 0)
        key = np.where(free, tpe * 16 + ix, -1)
        ks = np.unique(key[key >= 0])
        if not len(ks):
            break
        held = _srgb_to_linear(shown.astype(np.float64))
        held[free] = 0.0
        T = (s_blur - _gauss(held, PERCEIVED_SIGMA))[keep]
        B = _gauss((key[..., None] == ks[None, None, :]).astype(np.float64),
                   PERCEIVED_SIGMA)[keep]
        A = B.T @ B
        X0 = np.stack([_srgb_to_linear(np.asarray(cur[1][k // 16][k % 16], np.float64))
                       for k in ks])
        lam = 1e-3 * float(np.trace(A)) / len(ks) + 1e-9
        try:
            X = np.linalg.solve(A + lam * np.eye(len(ks)), B.T @ T + lam * X0)
        except np.linalg.LinAlgError:
            break
        trial = None
        for step in (1.0, 0.5, 0.25):
            Xs = np.clip(X0 + step * (X - X0), 0.0, 1.0)
            cols = snap_md(_linear_to_srgb(Xs).reshape(-1, 1, 3)).reshape(-1, 3)
            P = [np.asarray(p, np.uint8).copy() for p in cur[1]]
            for k, c in zip(ks, cols):
                P[k // 16][k % 16] = c
            new = _learn_run(rgb, resp, P)
            s = score(new)
            if trial is None or s < trial[0]:
                trial = (s, new)
        if trial[0] >= cs - 1e-6:
            break
        cs, cur = trial
    return cur


def learn_palettes(rgb, resp, best, seed=0, rounds=2):
    """The new search, from the current result: never worse than it (by the
    plain error, or by the error the eye sees when there are dots)."""
    n = len(best[1])
    keep = ~_learn_hole(rgb, resp)
    dots = uses_dither(resp) and uniform_of(resp) <= 0

    def shown_err(c):
        # what the gallery shows: the error the eye sees with dots, the mean
        # error without them (the search itself weighs big errors more)
        if not keep.any():
            return c[0]
        sh = _learn_shown(rgb, resp, c)
        if dots:
            return percebido(rgb, sh, keep)
        return metrics(rgb[keep], sh[keep])["de_mean"]
    options = [best]
    if n > 1:
        sp = learn_split_seed(rgb, resp, n, seed)
        if sp is not None:
            alt = _learn_rounds(rgb, resp, _learn_run(rgb, resp, sp), seed + 17, rounds)
            options.append(alt)
            if alt[0] < best[0] - 1e-6:
                best = alt
    best = learn_swap(rgb, resp, best, seed, rounds)
    options.append(best)
    if dots:
        options.append(learn_dots(rgb, resp, min(options, key=shown_err), seed))
    return min(options, key=shown_err)


def learn_order(pals):
    """Idea 4: palettes in a chain of the most alike; the colours of each one
    under the most alike colours of the one before (index 0, the backdrop,
    stays). Only the order changes."""
    import itertools
    from scipy.optimize import linear_sum_assignment
    P = [np.asarray(p, np.uint8) for p in pals]
    n = len(P)
    if n < 2 or any(len(p) != len(P[0]) or len(p) < 3 for p in P):
        return P
    labs = [rgb_to_lab(p[1:].astype(np.float64)) for p in P]

    def match(a, b):
        d = dists(a, b)
        r, c = linear_sum_assignment(d)
        return c[np.argsort(r)], float(d[r, c].sum())
    cost = np.zeros((n, n))
    for i in range(n):
        for j in range(n):
            if i != j:
                cost[i, j] = match(labs[i], labs[j])[1]
    order = min(itertools.permutations(range(n)),
                key=lambda pr: (round(sum(cost[pr[i], pr[i + 1]] for i in range(n - 1)), 6),
                                float(luma(P[pr[0]][1:].astype(np.float64)).mean())))
    out = [P[order[0]]]
    prev = labs[order[0]]
    for j in order[1:]:
        cidx, _ = match(prev, labs[j])
        out.append(np.vstack([P[j][:1], P[j][1:][cidx]]))
        prev = labs[j][cidx]
    return out


# --------------------------------------------------------------------------
# v2.19: the second plane - two palettes on one tile
# --------------------------------------------------------------------------
# A map entry has one palette, so a tile shows 15 colours. But plane A lies
# over plane B and its index 0 is transparent: a cell drawn on both planes
# shows up to 30 colours of two palettes. Plane B keeps the usual conversion,
# a complete picture by itself, and plane A gets the pixels that another
# palette draws better, only on the cells where that pays (the "second plane"
# value: 0 = off, higher = used more). Every such cell costs a tile more.
# With shadow/highlight a cell is darkened only when BOTH planes are low
# priority, so the two tiles of a cell always share the state.
SECOND_PRICE = 12.0      # dE^2 (tile mean) a cell must gain at 50%
SECOND_MIN = 1.0         # and at 100%


def second_price(u):
    if u <= 0:
        return np.inf
    return max(SECOND_MIN, SECOND_PRICE * (1.0 - u) / u)


def second_prices(resp, rgb, n):
    """Per tile, what a cell must gain to use plane A (inf = never); None when
    no cell may (off, or one palette only: there is nothing to add)."""
    if n < 2:
        return None
    nh, nw = rgb.shape[0] // 8, rgb.shape[1] // 8
    base = float(resp.get("second") or 0.0)
    out = np.full((nh, nw), second_price(base))
    reg = _regions(resp, nh, nw)
    if reg is not None:
        for r, rc in enumerate(reg[1], 1):
            if rc.get("second") is not None:
                out[reg[0] == r] = second_price(rc["second"])
    return out if np.isfinite(out).any() else None


def _up8(a):
    return np.repeat(np.repeat(a, 8, 0), 8, 1)


def _tile_mean(a):
    h, w = a.shape
    return a.reshape(h // 8, 8, w // 8, 8).mean(axis=(1, 3))


class SecondPlane:
    """The choice of plane A for one picture and one set of palettes."""

    def __init__(self, rgb, pals, resp, idx, tile_pal, target=None):
        self.rgb, self.pals, self.resp = rgb, pals, resp
        self.h, self.w = rgb.shape[:2]
        self.n = len(pals)
        self.price = second_prices(resp, rgb, self.n)
        self.lab = rgb_to_lab(rgb if target is None else target).reshape(self.h, self.w, 3)
        self.eff = np.asarray(eff_pals(pals, resp), np.uint8)
        self.leff = np.stack([rgb_to_lab(p.astype(np.float64)) for p in self.eff])
        self.hole = (backdrop_mask(rgb, resp) if resp.get("key") is not None
                     else np.zeros((self.h, self.w), bool))
        self.specs = region_specs(resp, self.h // 8, self.w // 8)
        dot = np.zeros((self.h, self.w), bool)
        for d, _, _, tm in self.specs:
            if d != "none":
                dot |= True if tm is None else _up8(tm)
        self.dot = dot
        self.one = np.asarray(idx, np.uint8)            # plane B alone
        self.tp = np.asarray(tile_pal).astype(np.int64)
        self._plan()

    def error(self, shown):
        """Per pixel: squared error; with dots, as the eye mixes it plus a
        share of the grain (the same balance as the normal/shadow choice)."""
        d = self.lab - shown
        e = (d ** 2).sum(2)
        if self.dot.any():
            mixed = (_box3(d) ** 2).sum(2) + DITHER_GRAIN_W * e
            e = np.where(self.dot, mixed, e)
        e[self.hole] = 0.0
        return e

    def show(self, idx, tp, front=None, fpal=None):
        out = self.leff[_up8(tp), idx]
        if front is not None:
            on = front > 0
            out[on] = self.leff[_up8(fpal)[on], front[on]]
        return out

    def _other(self, k):
        """The k-th other palette of every cell, in the same state."""
        n = self.n
        return (self.tp % n + k) % n + (self.tp // n) * n

    def _pick(self, idx, options, allowed):
        """Best option per cell: options = [(front idx, back idx, palette)]."""
        e0 = _tile_mean(self.error(self.show(idx, self.tp)))
        gain = np.zeros(e0.shape)
        front = np.zeros((self.h, self.w), np.uint8)
        back = idx.copy()
        fpal = np.zeros(e0.shape, np.int64)
        for f, b, q in options:
            g = e0 - _tile_mean(self.error(self.show(b, self.tp, f, q)))
            g[~_tile_any(f > 0)] = 0.0
            better = (g > gain) & (g > self.price) & allowed
            if better.any():
                px = _up8(better)
                front[px], back[px] = f[px], b[px]
                fpal[better], gain[better] = q[better], g[better]
        return front, back, fpal, gain

    def _plan(self):
        """Paint with both palettes at once and split the result."""
        h, w, n = self.h, self.w, self.n
        flat = np.ascontiguousarray(self.lab).reshape(-1, 3)
        unions = {}
        options = []
        can = np.isfinite(self.price)
        for k in range(1, n):
            q = self._other(k)
            f = np.zeros((h, w), np.uint8)
            b = self.one.copy()
            lo, hi = np.minimum(self.tp, q), np.maximum(self.tp, q)
            for i, j in sorted({(int(a), int(c)) for a, c in zip(lo[can], hi[can])}):
                if (i, j) not in unions:
                    two = np.vstack([self.leff[i][1:], self.leff[j][1:]])
                    unions[i, j] = np.asarray(_paint_regions(
                        flat, two, (h, w), self.specs)[0]).reshape(h, w)
                u = unions[i, j]
                px = _up8((lo == i) & (hi == j) & can) & ~self.hole
                own = _up8(self.tp == i)        # the back palette is the first 15
                fr = px & ((u >= 15) == own)
                bk = px & ~fr
                f[fr] = (u[fr] % 15) + 1
                b[bk] = (u[bk] % 15) + 1
            options.append((f, b, q))
        # tiles the shadow clean-up repainted keep their flat colour
        self.front, self.back, self.fpal, self.gain = self._pick(self.one, options, can)

    def cost(self, idx=None, tp=None, front=None, fpal=None):
        """Total tile error plus the price of the cells on plane A."""
        idx = self.back if idx is None else idx
        tp = self.tp if tp is None else tp
        front = self.front if front is None else front
        fpal = self.fpal if fpal is None else fpal
        used = _tile_any(front > 0)
        return (float(_tile_mean(self.error(self.show(idx, tp, front, fpal))).sum())
                + float(self.price[used].sum()))

    def after_reduction(self, idx, tp):
        """Plane A for a plane B whose tiles were merged: cells that did not
        change keep theirs, the others are corrected pixel by pixel."""
        tp = np.asarray(tp).astype(np.int64)
        same = ~_tile_any(idx != self.back) & (tp == self.tp)
        keep = same & _tile_any(self.front > 0)
        old_tp, old_price = self.tp, self.price
        self.tp = tp
        eb = ((self.show(idx, tp) - self.lab) ** 2).sum(2)
        near = []
        for j in range(len(self.leff)):
            d = dists(self.lab.reshape(-1, 3), self.leff[j][1:])
            near.append((d.argmin(1).reshape(self.h, self.w).astype(np.uint8) + 1,
                         d.min(1).reshape(self.h, self.w)))
        ni = np.stack([a for a, _ in near])
        ne = np.stack([e for _, e in near])
        options = []
        for k in range(1, self.n):
            q = self._other(k)
            rows = _up8(q)[None]
            qi = np.take_along_axis(ni, rows, 0)[0]
            qe = np.take_along_axis(ne, rows, 0)[0]
            f = np.where((qe < eb - 1.0) & ~self.hole, qi, 0).astype(np.uint8)
            options.append((f, idx, q))
        front, _, fpal, gain = self._pick(idx, options, ~same & np.isfinite(self.price))
        px = _up8(keep)
        front[px] = self.front[px]
        fpal[keep], gain[keep] = self.fpal[keep], self.gain[keep]
        self.tp, self.price = old_tp, old_price
        return front, fpal, gain


def _tile_any(m):
    h, w = m.shape
    return m.reshape(h // 8, 8, w // 8, 8).any(axis=(1, 3))


def two_plane_peak(back, front, scope="view"):
    """window_peak of two planes: each one brings its own tiles (two images in
    the .res, the empty tile of plane A included)."""
    h, w = back.shape
    nh, nw = h // 8, w // 8
    ib = tile_ids(back).reshape(nh, nw)
    ia = tile_ids(front).reshape(nh, nw)
    wins = [(0, nw, 0, nh)] if scope == "image" else list(windows_of(nh, nw))
    best = (-1, 0, 0, 0, 0)
    for x0, x1, y0, y1 in wins:
        c = (int(np.unique(ib[y0:y1, x0:x1]).size)
             + int(np.unique(ia[y0:y1, x0:x1]).size))
        if c > best[0]:
            best = (c, x0, y0, x1, y1)
    return best + (len(wins),)


def drop_front(back, front, fpal, gain, cap, scope):
    """Empty the plane A cells that gain least until the cap holds."""
    front, fpal, gain = front.copy(), fpal.copy(), gain.copy()
    while True:
        c, x0, y0, x1, y1, _ = two_plane_peak(back, front, scope)
        used = _tile_any(front > 0)
        if c <= cap or not used.any():
            return front, fpal, gain
        ids = tile_ids(front).reshape(used.shape)
        win = np.zeros(used.shape, bool)
        win[y0:y1, x0:x1] = True
        win &= used
        if not win.any():
            return front, fpal, gain      # plane B alone is over the cap here
        kinds, inv = np.unique(ids[win], return_inverse=True)
        worth = np.bincount(inv.reshape(-1), gain[win])
        out = kinds[np.argsort(worth, kind="stable")[:c - cap]]
        gone = win & np.isin(ids, out)
        front[_up8(gone)] = 0
        fpal[gone], gain[gone] = 0, 0.0


def tile_room(w, h):
    """Tiles two planes can have in a picture of w x h px: all the video memory
    SGDK leaves below the first map (0xC000; 0xA800 with a 64x64 plane), less
    its 16 system tiles. More than this and a map is written over the tiles."""
    return (0xA800 if w > 256 and h > 256 else 0xC000) // 32 - 16


def second_build(rgb, pals, resp, vq=None, seed=0):
    """Both planes of a picture, inside the tile cap; None when no cell of
    this picture uses plane A (then the one-plane conversion stands).

    A cap typed by the author counts the tiles of the two planes; an automatic
    one (resp["cap_auto"]) is the plane B cap, and plane A comes on top, up to
    what the video memory holds (tile_room)."""
    if second_prices(resp, rgb, len(pals)) is None:
        return None
    idx, tile_pal, _, target = assign_target(rgb, pals, resp)
    sp = SecondPlane(rgb, pals, resp, idx, tile_pal, target)
    if not (sp.front > 0).any():
        return None
    eff = eff_pals(pals, resp)
    scope = resp.get("cap_scope", "image")

    def reduced(src, cap):
        i, tp, *_ = reduce_for_cap(src, eff, tile_pal, resp, cap, seed)
        return (i, np.asarray(tp)) + sp.after_reduction(i, tp)

    auto = vq is None or resp.get("cap_auto")
    limit = tile_room(rgb.shape[1], rgb.shape[0]) if auto else vq   # both planes
    most = limit if vq is None else min(limit, vq)                  # plane B
    res = reduced(sp.back, vq if auto else None)
    if two_plane_peak(res[0], res[2], scope)[0] > limit:
        # two ways to fit, the better picture wins (so never worse than one
        # plane with these palettes and this cap): a share for each plane, or
        # all the tiles plane B may have and plane A with the rest
        nb = count_for_cap(sp.back, resp)
        total = two_plane_peak(sp.back, sp.front, scope)[0]
        share = min(most, max(8, int(limit * nb / max(total, limit))))
        options = []
        for src, cap in ((sp.back, share), (sp.one, most)):
            i, tp, f, fp, g = reduced(src, cap)
            f, fp, g = drop_front(i, f, fp, g, limit, scope)
            options.append((sp.cost(i, tp.astype(np.int64), f, fp)
                            - float(sp.price[_tile_any(f > 0)].sum()),
                            (i, tp, f, fp, g)))
        res = min(options, key=lambda o: o[0])[1]
    i, tp, f, fp, _ = res
    if not (f > 0).any():
        return None
    n = len(pals)
    on = f > 0
    rows = np.where(on, _up8(fp), _up8(tp.astype(np.int64)))
    real, sh = split_tile_pal(tp, n)
    return {"idx": i, "tile_pal_eff": tp, "tile_pal": real, "shadow_mask": sh,
            "front": f, "front_pal": (fp % n).astype(np.uint8),
            "idx_both": np.where(on, f, i).astype(np.uint8),
            "rows_both": rows, "peak": two_plane_peak(i, f, "view"),
            "front_cells": int(_tile_any(on).sum())}


def _second_refit(sp, seed):
    """Each palette fitted to the pixels it shows, on either plane."""
    n, k = sp.n, 15
    on = sp.front > 0
    rows = np.where(on, _up8(sp.fpal), _up8(sp.tp))
    src = np.asarray(sp.rgb, np.float64)
    low = rows >= n
    fit = src
    if low.any():
        fit = src.copy()
        fit[low] = unshadow(src[low])
    lab = rgb_to_lab(fit).reshape(-1, 3)
    fresh, warm = [], []
    for i in range(n):
        px = lab[((rows % n == i) & ~sp.hole).reshape(-1)]
        if len(px) < k * 4:
            fresh.append(sp.pals[i])
            warm.append(sp.pals[i])
            continue
        for out, start in ((fresh, None), (warm, sp.pals[i])):
            if start is None:
                c, _ = kmeans_md(px, k, None, seed + i)
            else:
                c = _grid_steps(px, np.asarray(start, np.uint8)[1:])
            c = refine_palette(px, c, k, None, seed + i)
            out.append(finish_palette(px.reshape(-1, 1, 3), c, sp.resp))
    return fresh, warm


def _grid_steps(px, pal, rounds=4):
    """Lloyd on the MD grid: every colour goes to the grid colour that fits
    its pixels best (warm start, so a good palette is only improved)."""
    glab = rgb_to_lab(MD_GRID_RGB.astype(np.float64))
    pal = np.asarray(pal, np.uint8)
    for _ in range(rounds):
        who = dists(px, rgb_to_lab(pal.astype(np.float64))).argmin(1)
        new = pal.copy()
        for c in range(len(pal)):
            m = px[who == c]
            if len(m):
                # the sum over the group depends only on its mean
                new[c] = MD_GRID_RGB[dists(m.mean(0)[None], glab)[0].argmin()]
        if np.array_equal(new, pal):
            break
        pal = new
    return pal


SEARCH_TILES = 450       # tiles the colour-by-colour search looks at
SEARCH_TRIES = 700       # moves it tries


def search_palettes(rgb, resp, pals, seed=0, tries=SEARCH_TRIES, aim=None):
    """Colour-by-colour search for palettes, of one plane or of two.

    Works on a sample of tiles, without dither: every tile takes its cheapest
    option (one palette, or two of the same state plus the price of plane A;
    without the second plane only the first).
    A move swaps a colour between two palettes or drops a colour for one the
    picture has; then each colour goes to the grid colour that fits the pixels
    it paints. Only moves that lower the total stay. The k-means rounds alone
    stop early: they never move a colour from one palette to another. aim: the
    picture to look for instead of rgb (the backdrop is still the one of rgb).
    """
    n = len(pals)
    rnd = np.random.default_rng(1000 + seed)
    nh, nw = rgb.shape[0] // 8, rgb.shape[1] // 8
    hole = (backdrop_mask(rgb, resp) if resp.get("key") is not None
            else np.zeros(rgb.shape[:2], bool))
    art = np.nonzero((~_tile_holes(hole)).reshape(-1))[0]
    if not len(art):
        return pals
    if len(art) > SEARCH_TILES:
        art = np.sort(rnd.choice(art, SEARCH_TILES, replace=False))
    s = len(art)
    px = to_px_tiles(rgb if aim is None else aim)[art].reshape(-1, 3)
    gone = to_px_tiles(hole[..., None])[art].reshape(-1)
    lab = rgb_to_lab(px)
    grid = MD_GRID_RGB.astype(np.uint8)
    states = [grid] + ([shadow_palette(grid)] if shadow_on(resp) else [])
    dg = []
    for g in states:
        d = dists(lab, rgb_to_lab(np.asarray(g, np.float64))).astype(np.float32)
        d[gone] = 0.0
        dg.append(d)
    near = (dists(px.astype(np.float64), grid.astype(np.float64)).argmin(1))[~gone]
    price = second_prices(resp, rgb, n)
    two = price is not None
    if two:
        price = price.reshape(-1)[art]
    force = region_force(resp, nh, nw)
    bar = np.zeros((len(states), s))
    if force is not None and len(states) == 2:
        f = force.reshape(-1)[art]
        bar[0][f == 1] = 1e9
        bar[1][f == 0] = 1e9
    pairs = [(i, j) for i in range(n) for j in range(i + 1, n)] if two else []
    start = np.array([[int(((grid.astype(int) - np.asarray(c, int)) ** 2).sum(1).argmin())
                       for c in (list(np.asarray(p)[1:16]) + [np.asarray(p)[-1]] * 15)[:15]]
                      for p in pals])

    def tile(e):
        return e.reshape(s, 64).mean(1)

    across = [np.ascontiguousarray(d.T) for d in dg]   # a colour per row: fast

    def look(p, was=None):
        """(cost, option per tile, error per state and palette). was: palettes
        and errors seen before, so only the palettes that changed are measured."""
        keep = [was is not None and np.array_equal(p[i], was[0][i]) for i in range(n)]
        e = [[was[1][st][i] if keep[i] else d[p[i]].min(0) for i in range(n)]
             for st, d in enumerate(across)]
        opts = []
        for st in range(len(dg)):
            opts += [tile(e[st][i]) + bar[st] for i in range(n)]
            opts += [tile(np.minimum(e[st][i], e[st][j])) + price + bar[st] for i, j in pairs]
        o = np.stack(opts)
        return float(o.min(0).sum()), o.argmin(0), e

    def steps(p, rounds, seen=None):
        cost, pick, e = seen or look(p)
        per = n + len(pairs)
        for _ in range(rounds):
            total = np.zeros((n, 15, len(grid)))
            count = np.zeros((n, 15), int)
            opt = np.repeat(pick, 64)
            for st, d in enumerate(dg):
                own = np.full(len(opt), -1)
                for i in range(n):
                    own[opt == st * per + i] = i
                for k, (i, j) in enumerate(pairs):
                    m = opt == st * per + n + k
                    own[m] = np.where(e[st][i][m] <= e[st][j][m], i, j)
                for i in range(n):
                    m = np.nonzero((own == i) & ~gone)[0]
                    if not len(m):
                        continue
                    c = d[np.ix_(m, p[i])].argmin(1)
                    for col in np.unique(c):
                        g = m[c == col]
                        total[i, col] += d[g].sum(0)
                        count[i, col] += len(g)
            q = np.where(count > 0, total.argmin(2), p)
            c2, pick2, e2 = look(q, (p, e))
            if c2 >= cost - 1e-3:
                break
            p, cost, pick, e = q, c2, pick2, e2
        return p, cost, e

    p, cost, e = steps(start, 25)
    for _ in range(tries):
        q = p.copy()
        if n > 1 and rnd.random() < 0.4:
            i, j = rnd.choice(n, 2, replace=False)
            a, b = rnd.integers(15), rnd.integers(15)
            q[i, a], q[j, b] = p[j, b], p[i, a]
        else:
            q[rnd.integers(n), rnd.integers(15)] = near[rnd.integers(len(near))]
        seen = look(q, (p, e))
        if seen[0] < cost * 1.01:
            q, c2, e2 = steps(q, 3, seen)
            if c2 < cost - 1e-3:
                p, cost, e = q, c2, e2
    out = []
    for i in range(n):
        c = refine_palette(lab[~gone], grid[p[i]], 15, None, seed + i)
        out.append(finish_palette(lab[~gone].reshape(-1, 1, 3), c, resp))
    return out


def to_px_tiles(a):
    """(h, w, c) -> (tiles, 64, c), row-major."""
    h, w, c = a.shape
    return a.reshape(h // 8, 8, w // 8, 8, c).transpose(0, 2, 1, 3, 4).reshape(-1, 64, c)


def _tile_holes(hole):
    """Tiles that are all backdrop."""
    h, w = hole.shape
    return hole.reshape(h // 8, 8, w // 8, 8).all(axis=(1, 3))


def second_palettes(rgb, resp, pals, seed=0, rounds=3):
    """Go on from the one-plane palettes, now counting what plane A adds."""
    def run(p):
        idx, tp, _, target = assign_target(rgb, p, resp)
        sp = SecondPlane(rgb, p, resp, idx, tp, target)
        return sp.cost(), p, sp
    best = min([run(pals), run(search_palettes(rgb, resp, pals, seed))],
               key=lambda c: c[0])
    for r in range(2 * rounds):
        cands = [run(c) for c in _second_refit(best[2], seed + 17 * (r + 1))]
        new = min(cands, key=lambda c: c[0])
        if new[0] >= best[0] - 1e-6:
            break
        best = new
    return best[1], best[2].back, best[2].tp.astype(np.uint8)


def finish_palette(sub, pal_x, resp):
    # index 0 is the shared backdrop, so the 15 colours are arranged on 1..15
    chave = np.asarray(resp.get("key") or (0, 0, 0), np.uint8).reshape(1, 3)
    nodith = {"dithering": "none", "transparency": True, "key": resp.get("key"),
              "key_src": resp.get("key_src")}
    idx_t = paint(sub, [np.vstack([chave, pal_x])], nodith, [(0, sub.shape[0])])[0]
    idx_t = np.clip(idx_t.astype(np.int16) - 1, 0, len(pal_x) - 1).astype(np.uint8)
    pal_x, _ = arrange15(pal_x, idx_t)
    return np.vstack([chave, pal_x])


BAND_MIN_PX = 64   # art pixels a band needs to seed its palette by itself


def palettes_per_band(rgb, resp, bands, weights_fn=None, seed=0):
    k = 15
    out = []

    def art(y0, y1):
        sub = rgb[y0:y1]
        lab = rgb_to_lab(sub).reshape(-1, 3)
        weights = weights_fn(y0, y1, sub, lab) if weights_fn else None
        weights = None if weights is None else np.asarray(weights, np.float64).reshape(-1)
        if resp.get("key") is not None:
            m = backdrop_mask(sub, resp).reshape(-1)
            lab = lab[~m]
            if weights is not None:
                weights = weights[~m]
        return sub, lab, weights

    for i, (y0, y1) in enumerate(bands):
        sub, lab, weights = art(y0, y1)
        if len(lab) < BAND_MIN_PX:
            # a band that is (almost) all backdrop - the transparent bottom of
            # a strip - had no pixels to seed from and k-means divided by zero;
            # it takes the art of the whole picture (the tiles pick afterwards)
            sub, lab, weights = art(0, rgb.shape[0])
        if len(lab) == 0:
            # nothing but backdrop in the whole picture: a palette of it
            key = np.asarray(resp.get("key") or (0, 0, 0), np.uint8).reshape(1, 3)
            out.append(np.repeat(key, 16, 0))
            continue
        pal_x, _ = kmeans_md(lab, k, weights, seed + i)
        pal_x = refine_palette(lab, pal_x, k, weights, seed + i)
        out.append(finish_palette(sub, pal_x, resp))
    return out


def worst_case_weights(rgb, pals, idx, tile_pal, resp=None):
    """Weight on the pixels the current result gets worst, tile palettes included."""
    pal_img = np.asarray(eff_pals(pals, resp or {}), np.uint8)
    rows = np.repeat(np.repeat(tile_pal, 8, 0), 8, 1)
    rec = pal_img[rows, idx]
    a = rgb_to_lab(rgb.reshape(-1, 3))
    b = rgb_to_lab(rec.reshape(-1, 3))
    err = np.sqrt(((a - b) ** 2).sum(1))
    return 1.0 + 3.0 * (err / (err.mean() + 1e-6)) ** 1.5





def make_samples(rgb, resp, seed=0):
    """Four complete results with the fixed palette answers. Slots never move."""
    h, w = rgb.shape[:2]
    n = int(resp["palettes"])

    existing = resp.get("palette_file")
    if existing:
        if n > 1:
            raise SystemExit("a palette file works for 1 palette; for N use an own palette.")
        pal = load_palette(existing)
        if len(pal) < 16:
            # index 0 is the shared backdrop, never a colour of its own
            chave = np.asarray(resp.get("key") or (0, 0, 0), np.uint8).reshape(1, 3)
            pal = np.vstack([chave, pal])[:16]
        pals = [pal[:16]]
        idx0, _ = paint(rgb, pals, resp, [(0, h)])
        base = count_for_cap(idx0, resp)
        cap = resp.get("max_tiles")
        top = base if not cap else min(base, cap)
        plan = [(1.0, "100%", "fidelity"), (0.85, "85%", "balance-85"),
                (0.65, "65%", "balance-65"), (0.45, "45%", "balance-45")]
        out = []
        for f, label, recipe in plan:
            vq = max(8, int(f * top))
            if f >= 1:
                vq = None if top >= base else top
            out.append(dict(recipe=recipe, label=label, pals=pals, dither=None, vq=vq))
        return out

    pals_a, idx_a, tp_a = optimize_palettes(rgb, resp, seed)

    # B: worst case, weight on the error left by the per-tile result A
    weights = worst_case_weights(rgb, pals_a, idx_a, tp_a, resp)
    pals_b, _, _ = optimize_palettes(rgb, resp, seed + 10,
                                     weights=lambda y0, y1, sub, lab: weights[y0 * w:y1 * w],
                                     px_weights=weights)

    base = count_for_cap(idx_a, resp)
    cap = resp.get("max_tiles")
    top = base if not cap else min(base, cap)
    a_vq = cap if (cap and cap < base) else None
    same_pal = all(np.array_equal(np.asarray(a), np.asarray(b))
                   for a, b in zip(pals_a, pals_b))
    if same_pal:
        # no distinct worst-case palette: B becomes a dither comparison and C
        # keeps the old economy fallback so the slot is not a duplicate of D
        recipes = [
            dict(recipe="fidelity", label="fidelity", pals=pals_a, vq=a_vq, dither=None),
            dict(recipe="worst-case", label="worst case", pals=pals_a, vq=a_vq, dither=None),
            dict(recipe="economy", label="economy", pals=pals_a, vq=max(8, int(0.60 * top)), dither=None),
            dict(recipe="balance", label="balance", pals=pals_a, vq=max(8, int(0.85 * top)), dither=None),
        ]
        alt = "none" if resp["dithering"] != "none" else "ordered8"
        recipes[1] = dict(recipe="dither", label=f"dither {alt}", pals=pals_a, vq=None, dither=alt)
    else:
        # C: same 85% budget as D, but with B's worst-case palette. This is the
        # balanced comparison the author asked for: A vs B at 100% and at 85%.
        recipes = [
            dict(recipe="fidelity", label="fidelity", pals=pals_a, vq=a_vq, dither=None),
            dict(recipe="worst-case", label="worst case", pals=pals_b, vq=a_vq, dither=None),
            dict(recipe="balance-worst", label="balance worst", pals=pals_b,
                 vq=max(8, int(0.85 * top)), dither=None),
            dict(recipe="balance", label="balance", pals=pals_a, vq=max(8, int(0.85 * top)), dither=None),
        ]
    return recipes





def load_palette(path):
    if path.lower().endswith(".png"):
        im = Image.open(path)
        raw = im.getpalette() or []
        colors = np.array(raw, np.uint8).reshape(-1, 3)[:16]
    else:
        lines = [l.strip() for l in open(path, encoding="utf-8", errors="replace") if l.strip()]
        if lines and lines[0].upper() == "JASC-PAL":
            lines = lines[3:]
        colors = np.array([[int(x) for x in l.split()[:3]] for l in lines], np.uint8)
    return snap_md(colors.astype(np.float64))


def palette_colors(path):
    """Every colour of one palette file, in order (up to 64), as RGB uint8.

    .pal: JASC-PAL or plain "R G B" lines (other lines are skipped).
    .png: an indexed PNG gives its palette entries; any other PNG gives its
    pixels row by row when it has at most 64 of them (a 16x1 or 16x4 strip),
    else its distinct colours in the order they first appear."""
    if not os.path.isfile(path):
        raise SystemExit(f"palette file not found: {path}")
    if path.lower().endswith(".png"):
        with Image.open(path) as im:
            if im.mode == "P":
                raw = im.getpalette() or []
                used = int(np.asarray(im).max()) + 1 if im.size[0] * im.size[1] else 0
                cols = np.array(raw, np.uint8).reshape(-1, 3)
                # Pillow pads some palettes to 256 entries: keep what the
                # pixels use, or the whole stored palette when it is short
                n = len(cols) if len(cols) <= 64 else max(used, 1)
                cols = cols[:n]
            else:
                px = np.asarray(im.convert("RGB")).reshape(-1, 3)
                if len(px) <= 64:
                    cols = px
                else:
                    _, first = np.unique(px, axis=0, return_index=True)
                    cols = px[np.sort(first)]
    else:
        with open(path, encoding="utf-8", errors="replace") as fh:
            lines = [l.strip() for l in fh if l.strip()]
        count = None
        if lines and lines[0].upper() == "JASC-PAL":
            # header: JASC-PAL, version, number of colours
            if len(lines) > 2 and lines[2].isdigit():
                count = int(lines[2])
            lines = lines[3:]
        rows = []
        for line in lines:
            parts = line.replace(",", " ").replace(";", " ").split()
            try:
                vals = [float(p) for p in parts[:3]]
            except ValueError:
                continue
            if len(vals) == 3 and all(0 <= v <= 255 for v in vals):
                rows.append([int(round(v)) for v in vals])
        if count is not None:
            rows = rows[:count]
        cols = np.array(rows, np.uint8).reshape(-1, 3)
    if len(cols) == 0:
        raise SystemExit(f"no colours found in the palette file: {path}")
    if len(cols) > 64:
        raise SystemExit(f"{path}: {len(cols)} colours; the Mega Drive has 4 "
                         "palettes of 16 (64 colours at most)")
    return np.asarray(cols, np.uint8)


def palette_file_list(text):
    """The files of a palette option: one path, or several separated by ';'."""
    if text is None:
        return []
    if isinstance(text, (list, tuple)):
        items = list(text)
    else:
        items = str(text).split(";")
    return [p.strip().strip('"') for p in items if p and p.strip().strip('"')]


def load_palette_set(text, key):
    """Fixed palettes from one or more files (v2.13, for the sweep).

    Every file is cut in blocks of 16 colours, each block is one palette.
    In a block of 16, colour 0 is the backdrop slot (transparent on the MD):
    it is replaced by the backdrop the conversion uses, and colours 1..15 are
    the palette. A shorter block (a file with 15 colours or fewer) has only
    colours: they go to 1..n and the last one fills the free slots. Colours
    are moved to the nearest Mega Drive colour. Returns (palettes, notes)."""
    files = palette_file_list(text)
    if not files:
        return None, []
    chave = np.asarray(key if key is not None else (0, 0, 0), np.uint8).reshape(1, 3)
    pals, notes = [], []
    for f in files:
        cols = palette_colors(f)
        snapped = snap_md(cols.astype(np.float64).reshape(1, -1, 3))[0]
        moved = int((snapped != cols).any(1).sum())
        blocks = [snapped[i:i + 16] for i in range(0, len(snapped), 16)]
        desc = []
        for b in blocks:
            body = b[1:] if len(b) == 16 else b
            body = np.vstack([body] + [body[-1:]] * (15 - len(body)))
            pals.append(np.vstack([chave, body[:15]]).astype(np.uint8))
            desc.append("16 (colour 0 = backdrop)" if len(b) == 16 else f"{len(b)}")
        notes.append(f"{os.path.basename(f)}: {len(cols)} colours -> "
                     f"{len(blocks)} palette{'s' if len(blocks) > 1 else ''} "
                     f"({', '.join(desc)})"
                     + (f"; {moved} moved to the nearest MD colour" if moved else ""))
    if len(pals) > 4:
        raise SystemExit(f"{len(pals)} palettes in the palette file(s); the Mega "
                         "Drive has 4")
    return pals, notes


# --------------------------------------------------------------------------
# comparison sheet
# --------------------------------------------------------------------------
def font(size):
    for name in ("arial.ttf", "segoeui.ttf", "DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except Exception:
            pass
    return ImageFont.load_default()


def best_crop(ref, results, cw, ch, step=8):
    h, w = ref.shape[:2]
    cw, ch = min(cw, w), min(ch, h)
    acc = np.zeros((h, w), np.float64)
    lab_ref = rgb_to_lab(ref.reshape(-1, 3))
    for r in results:
        de = np.sqrt(((lab_ref - rgb_to_lab(r["rgb"].reshape(-1, 3))) ** 2).sum(1)).reshape(h, w)
        acc += de
    best, where = -1.0, (0, 0)
    for y in range(0, h - ch + 1, step):
        for x in range(0, w - cw + 1, step):
            v = acc[y:y + ch, x:x + cw].mean()
            if v > best:
                best, where = v, (x, y)
    return where[0], where[1], cw, ch


def _wrap(dr, text, fnt, maxw):
    """Break a caption into as many lines as it needs to fit the column."""
    words, lines, cur = text.split(" "), [], ""
    for w in words:
        t = (cur + " " + w).strip()
        if not cur or dr.textlength(t, font=fnt) <= maxw:
            cur = t
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines


def sheet(ref_rgb, items, path, crop, ref_label="", extras=None):
    f_txt, f_small = font(15), font(12)
    W, H = ref_rgb.width, ref_rgb.height
    cx, cy, cw, ch = crop
    margin, gap = 14, 12
    extras = extras or []

    # the caption must fit the column, otherwise it lands on top of the next one
    dr0 = ImageDraw.Draw(Image.new("RGB", (8, 8)))
    blocks = [_wrap(dr0, it["line"], f_small, W - 4) for it in items]
    nlines = max(len(b) for b in blocks)
    header = 21 + 13 * nlines + 8

    ex_blocks = [_wrap(dr0, lab, f_small, W - 4) for lab, _im in extras] if extras else []
    n_ex = max((len(b) for b in ex_blocks), default=0)
    extra_h = (16 + 13 * n_ex + 8 + H) if extras else 0

    width = 4 * W + 3 * gap + 2 * margin
    height = 26 + H + 12 + header + H + 12 + 22 + ch * 2 + 16 + extra_h
    img = Image.new("RGB", (width, height), (22, 22, 26))
    dr = ImageDraw.Draw(img)
    dr.text((margin, 10), f"reference — {ref_label}", font=f_small, fill=(150, 220, 150))
    img.paste(ref_rgb, (margin, 26))
    y = 26 + H + 12
    for k, it in enumerate(items):
        x = margin + k * (W + gap)
        dr.text((x, y), it["title"], font=f_txt, fill=(255, 255, 255))
        for i, ln in enumerate(blocks[k]):
            dr.text((x, y + 21 + 13 * i), ln, font=f_small, fill=(140, 190, 255))
        img.paste(it["img"], (x, y + header))
    y += header + H + 12
    dr.text((margin, y), f"detail 2x — same region ({cx},{cy})", font=f_small, fill=(160, 160, 160))
    y += 22
    for k, it in enumerate(items):
        x = margin + k * (W + gap)
        d = it["img"].crop((cx, cy, cx + cw, cy + ch)).resize((cw * 2, ch * 2), Image.NEAREST)
        img.paste(d, (x, y))
    y += ch * 2
    if extras:
        y += 16
        for k, (label, im) in enumerate(extras):
            x = margin + k * (W + gap)
            for i, ln in enumerate(ex_blocks[k]):
                dr.text((x, y + 13 * i), ln, font=f_small, fill=(255, 220, 150))
            img.paste(im, (x, y + 13 * n_ex + 8))
    img.save(path, quality=92, subsampling=0)
    return path


# --------------------------------------------------------------------------
# questions
# --------------------------------------------------------------------------
def empty_profile():
    return {"version": 1, "choices": [],
            "preferences": {"palettes": 1, "palette_file": None, "mode": "normal",
                            "transparency": False, "dithering": "ordered4",
                            "dither_strength": DITHER_DEFAULT,
                            "scroll": False, "resize": "none", "resize_method": "nearest", "max_tiles": None, "cap_scope": "image", "oversize": "resize", "shadow_clean": True, "shadow_contour": True,
                            "recipe": "fidelity", "lambda": 0.35, "vq": None}}


def load_profile():
    if os.path.exists(PROFILE):
        try:
            d = json.load(open(PROFILE, encoding="utf-8"))
            base = empty_profile()
            base["preferences"].update(d.get("preferences", {}))
            base["choices"] = d.get("choices", [])
            return base
        except Exception:
            pass
    return empty_profile()


def save_profile(p):
    json.dump(p, open(PROFILE, "w", encoding="utf-8"), ensure_ascii=False, indent=2)


def _ask(text, default, options=None):
    if options:
        while True:
            r = input(f"{text} [{'/'.join(options)}] ({default}): ").strip().lower() or default
            if r in options:
                return r
            print("  invalid answer")
    return input(f"{text} ({default}): ").strip() or default


def ask(args, profile):
    """Ask the five setup questions.

    - Always asks. Skipping requires an explicit --no-ask.
    - The defaults shown are the factory values, never the last answers.
    - The stored profile is used only by --no-ask, as a fallback.
    - A value given on the command line counts as an answer and makes the tool
      skip only that one question.
    """
    stored = profile["preferences"]

    if getattr(args, "no_ask", False):
        print("[-no-ask] no questions: using the stored answers as fallback")
        return {
            "palettes": args.palettes or stored["palettes"],
            "palette_file": getattr(args, "palette_file", None) or stored.get("palette_file"),
            "mode": args.mode or stored["mode"],
            "transparency": (args.transparency == "yes") if getattr(args, "transparency", None) else stored["transparency"],
            "dithering": args.dithering or stored["dithering"],
            "dither_strength": (getattr(args, "dither_strength", None)
                                or stored.get("dither_strength", DITHER_DEFAULT)),
            "scroll": (args.scroll == "yes") if getattr(args, "scroll", None) else stored["scroll"],
            "resize": resize_text(args.resize or stored["resize"]),
            "resize_method": resize_method(getattr(args, "resize_method", None)
                                           or stored.get("resize_method", "nearest")),
            "max_tiles": (args.max_tiles if getattr(args, "max_tiles", None) is not None
                          else stored.get("max_tiles")),
            "cap_scope": (getattr(args, "cap_scope", None)
                          or stored.get("cap_scope", "image")),
            "backdrop": (getattr(args, "backdrop", None)
                         or stored.get("backdrop", "border")),
            "backdrop_rgb": (getattr(args, "backdrop_color", None)
                             or stored.get("backdrop_rgb")),
            "oversize": (getattr(args, "oversize", None)
                         or stored.get("oversize", "resize")),
            "shadow_clean": (getattr(args, "shadow_edges", None) != "dotted"
                             if getattr(args, "shadow_edges", None)
                             else stored.get("shadow_clean", True)),
            "shadow_contour": (getattr(args, "shadow_contours", None) != "off"
                               if getattr(args, "shadow_contours", None)
                               else stored.get("shadow_contour", True)),
        }

    factory = empty_profile()["preferences"]

    print("\n--- palette (applies to all four samples) ---")

    if getattr(args, "palettes", None):
        n = int(args.palettes)
        print(f"1) palettes: {n} (from the command line)")
    else:
        n = int(_ask("1) How many palettes (1 to 4, each tile picks its best one)?",
                str(factory["palettes"])))
    if n < 1 or n > 4:
        raise SystemExit("1 to 4 palettes.")

    palette_file = getattr(args, "palette_file", None)
    if palette_file:
        print(f"2) palette file: {palette_file} (from the command line)")
    else:
        if _ask("2) Own palette or a file?", "o", ["o", "f"]) == "f":
            palette_file = input("   path to the .pal or .png: ").strip()
    if palette_file and not os.path.exists(palette_file):
        raise SystemExit(f"not found: {palette_file}")

    if getattr(args, "mode", None):
        mode = args.mode
        print(f"3) mode: {mode} (from the command line)")
    else:
        mode = _ask("3) Mode (normal, shadow, highlight, both)", factory["mode"], list(MODES))

    shadow_clean = True
    if mode in ("shadow", "both"):
        if getattr(args, "shadow_edges", None):
            shadow_clean = args.shadow_edges != "dotted"
            print(f"3b) shadow border: {args.shadow_edges} (from the command line)")
        else:
            shadow_clean = _ask("3b) Shadow: flat dark areas ringed by bright detail -"
                                " clean border (one solid colour) or dotted?",
                                "clean", ["clean", "dotted"]) == "clean"
    shadow_contour = True
    if mode in ("shadow", "both"):
        if getattr(args, "shadow_contours", None):
            shadow_contour = args.shadow_contours != "off"
            print(f"3c) keep contours: {args.shadow_contours} (from the command line)")
        else:
            shadow_contour = _ask("3c) Shadow: keep flat shapes with a sharp outline (doors,"
                                  " windows) whole - contour before colour (on) or not (off)?",
                                  "on", ["on", "off"]) == "on"

    if getattr(args, "backdrop", None):
        backdrop = args.backdrop
        print(f"4) backdrop: {backdrop} (from the command line)")
    else:
        backdrop = _ask("4) Backdrop colour, index 0 of every palette"
                        " (border or a fixed one)?", "border", ["border", "color"])
    backdrop_rgb = getattr(args, "backdrop_color", None)
    if backdrop == "color" and not backdrop_rgb:
        while True:
            txt = input("   RRGGBB of the backdrop: ").strip().lstrip("#")
            try:
                if len(txt) == 6:
                    int(txt, 16)
                    backdrop_rgb = txt
                    break
            except ValueError:
                pass
            print("   six hex digits, like 101820")
    # index 0 is ALWAYS the backdrop, so the palette machinery always runs in
    # "hole" mode: 15 own colours at 1..15 plus the shared backdrop at 0
    trans = True

    if getattr(args, "dithering", None):
        dith = args.dithering
        print(f"5) dithering: {dith} (from the command line)")
    else:
        dith = _ask("5) Dithering (" + ", ".join(DITHERS) + ")",
                    factory["dithering"], list(DITHERS))

    if dith == "none":
        dst = DITHER_DEFAULT
    elif getattr(args, "dither_strength", None):
        dst = strength_text(args.dither_strength)
        print(f"5b) dither strength: {dst}% (from the command line)")
    else:
        while True:
            dst = _ask("5b) Dither strength, 0 to 100% (0 = no dots, 25 = few specks, "
                       "75 = more colour, 100 = most dots)", factory["dither_strength"])
            try:
                dst = strength_text(dst)
                break
            except SystemExit as e:
                print(f"  {e}")

    if n > 4:
        raise SystemExit("1 to 4 palettes.")

    method = "nearest"
    if getattr(args, "cmd", "sample") != "sample":
        scroll, resize = stored["scroll"], stored["resize"]
        method = stored.get("resize_method", "nearest")
    else:
        if getattr(args, "scroll", None):
            scroll = args.scroll == "yes"
            print(f"6) background that scrolls: {'yes' if scroll else 'no'} (from the command line)")
        else:
            scroll = _ask("6) Background that scrolls (a plane that pans)?", "n", ["y", "n"]) == "y"
        hint = "height" if scroll else "width"
        if getattr(args, "resize", None):
            resize = resize_text(args.resize)
            print(f"7) resize: {resize} (from the command line)")
        else:
            while True:
                txt = _ask("7) Resize: width (320 wide), height (224 tall), none, or a size:"
                           " 400x = width 400 keeping the aspect ratio, x300 = height 300"
                           " keeping it, 400x300 = both sides (aspect not kept)", hint)
                try:
                    resize = resize_text(txt)
                    break
                except SystemExit as exc:
                    print(f"  invalid answer: {exc}")
        if resize != "none":
            if getattr(args, "resize_method", None):
                method = resize_method(args.resize_method)
                print(f"7b) resize method: {method} (from the command line)")
            else:
                method = _ask("7b) Resize method: nearest (keeps the pixels, adds no colour)"
                              " or an interpolation (smoother, adds in-between colours)?",
                              "nearest", list(RESIZE_METHODS))

    max_tiles = None
    if getattr(args, "cmd", "sample") == "sample":
        if getattr(args, "max_tiles", None) is not None:
            max_tiles = int(args.max_tiles)
            print(f"8) max unique tiles: {max_tiles} (from the command line)")
        else:
            while True:
                txt = _ask("8) Maximum unique tiles for the final image"
                           " (0 or 'no' = keep the standard four samples)", "0")
                if txt.strip().lower() in ("", "n", "no", "nao", "n\u00e3o", "none", "-"):
                    max_tiles = 0
                    break
                try:
                    max_tiles = int(txt)
                except ValueError:
                    print("  invalid answer")
                    continue
                if max_tiles < 0:
                    print("  invalid answer")
                    continue
                break
        max_tiles = None if max_tiles == 0 else max(8, max_tiles)

    cap_scope = "image"
    if getattr(args, "cmd", "sample") == "sample" and max_tiles:
        if getattr(args, "cap_scope", None):
            cap_scope = args.cap_scope
            print(f"8b) tile cap scope: {cap_scope} (from the command line)")
        elif getattr(args, "no_ask", False):
            cap_scope = stored.get("cap_scope", "image")
            print(f"[-no-ask] tile cap scope: {cap_scope} (stored fallback)")
        else:
            cap_scope = _ask("8b) Does the tile cap apply to the whole image"
                             " or to each 320x240 view?", "image", ["image", "view"])

    return {"palettes": n, "palette_file": palette_file, "mode": mode,
            "transparency": trans, "dithering": dith, "dither_strength": dst,
            "scroll": scroll, "resize": resize, "resize_method": method,
            "max_tiles": max_tiles, "cap_scope": cap_scope, "backdrop": backdrop, "backdrop_rgb": backdrop_rgb,
            "shadow_clean": shadow_clean, "shadow_contour": shadow_contour}


# --------------------------------------------------------------------------
# commands
# --------------------------------------------------------------------------
def write_indexed_png(idx, pals, path, tile_pal=None, shadow_mask=None):
    """P-mode PNG in the rescomp format.

    bits 4-5 carry the palette, bit 7 the priority: rescomp turns bit 7 into the
    tile's priority bit in the map, and with shadow/highlight enabled a low
    priority tile is darkened by the VDP. So "shadow per tile" is written here,
    not in code.
    """
    out = np.ascontiguousarray(idx, np.uint8).copy()
    if tile_pal is not None:
        rows = np.repeat(np.repeat(tile_pal, 8, 0), 8, 1).astype(np.uint8)
        out |= (rows << 4)
    prio = np.full(out.shape, 0x80, np.uint8)
    if shadow_mask is not None:
        # True = the VDP darkens this tile, so its priority bit must be 0
        escuro = np.repeat(np.repeat(np.asarray(shadow_mask, bool), 8, 0), 8, 1)
        prio[escuro] = 0x00
    out |= prio
    im = Image.fromarray(out, "P")
    # every palette at 16 * p and again at 128 + 16 * p (priority bit set), so
    # each pixel value points at its real colour. v1 wrote only palette 0, and
    # every pixel with bit 7 set (all of them) showed black in any viewer.
    flat = np.zeros((256, 3), np.uint8)
    for p, pal in enumerate(pals[:4]):
        colors = np.asarray(pal, np.uint8)[:16]
        flat[16 * p:16 * p + len(colors)] = colors
        flat[128 + 16 * p:128 + 16 * p + len(colors)] = colors
    im.putpalette(flat.reshape(-1).tolist())
    im.save(path)





def segments_of(h, w, limit=PLANE_MAX):
    """Cut the image into as few pieces as fit limit, as evenly as they can be.

    Every cut lands on a multiple of 8 and no piece is smaller than 8 px, so a
    632 px side becomes 312 + 320 instead of 512 + a 120 px leftover (or, worse,
    520 -> 512 + an 8 px sliver).
    """
    def cuts(size):
        n = max(1, -(-size // limit))
        if n == 1:
            return [(0, size)]
        step = max(8, (size // n) // 8 * 8)
        out, pos = [], 0
        for i in range(n - 1):
            nxt = pos + step
            if size - nxt < 8 * (n - i - 1):
                nxt = size - 8 * (n - i - 1)
            out.append((pos, nxt))
            pos = nxt
        out.append((pos, size))
        return out

    return [(x0, x1, y0, y1) for (y0, y1) in cuts(h) for (x0, x1) in cuts(w)]


def scale_to_fit(rgb, limit=PLANE_MAX, method="nearest"):
    """Shrink to the biggest plane (nearest by default: no invented colours)."""
    h, w = rgb.shape[:2]
    if max(h, w) <= limit:
        return rgb
    f = limit / max(h, w)
    nw, nh = max(8, int(round(w * f))), max(8, int(round(h * f)))
    return np.asarray(Image.fromarray(rgb).resize((nw, nh), _PIL_RESIZE[resize_method(method)]),
                      np.uint8)


def apply_pad(rgb, a):
    if getattr(a, "no_pad", False):
        return rgb, ""
    h, w = rgb.shape[:2]
    out, (pw, ph) = pad8(rgb, parse_fill(getattr(a, "pad_color", None)))
    if not (pw or ph):
        return out, ""
    edges = []
    if ph:
        edges.append(f"{ph} row(s) at the bottom")
    if pw:
        edges.append(f"{pw} column(s) at the right")
    return out, f"  \u00b7  padded {w}x{h} -> {w + pw}x{h + ph} ({', '.join(edges)})"


def c_name(s):
    """A name that works as a C symbol in the generated code."""
    s = re.sub(r"[^0-9A-Za-z_]", "_", os.path.splitext(os.path.basename(s))[0])
    return s if s and not s[0].isdigit() else "img_" + s


def run_samples(rgb, resp, a, folder, title, export_name=None):
    """Four complete results for one image (or one segment)."""
    floor = metrics(rgb, snap_md(rgb))["de_mean"]
    recipes = make_samples(rgb, resp, a.seed)

    os.makedirs(folder, exist_ok=True)
    gain = resp.get("gain", 1.0)
    items, data, results = [], [], []
    for n, r in enumerate(recipes, 1):
        resp_r = dict(resp)
        if r.get("dither"):
            resp_r["dithering"] = r["dither"]
        res = build(rgb, r["pals"], resp_r, r["vq"], a.seed + n)
        results.append(res)
        write_indexed_png(res["idx"], r["pals"], os.path.join(folder, f"{n}_idx.png"),
                          res["tile_pal"], res.get("shadow_mask"))
        preview = Image.fromarray(res["rgb"])
        preview.save(os.path.join(folder, f"{n}.png"))
        letter = LETTERS[n - 1]
        label = f"{n} \u00b7 {letter} - {r['label']}"
        line = (f"{resp['palettes']} pal \u00b7 {res['tiles']} tiles \u00b7 "
                f"{(res['bytes_tiles'] + res['bytes_map']) // 1024} KB \u00b7 "
                f"dE {res['de_mean']:.2f} (+{res['de_mean'] - floor:.2f} from floor)")
        if resp.get("cap_scope") == "view" and resp.get("max_tiles"):
            line += (f" \u00b7 worst view {res['window_tiles']}"
                     f" at y {res['window_y0']}..{res['window_y1']}")
        if res.get("shadow_mask") is not None:
            line += f" \u00b7 shadow {int(res['shadow_mask'].sum())} tiles"
        items.append({"title": label, "line": line, "img": preview})
        data.append({"n": n, "letter": letter, "label": label, "recipe": r["recipe"],
                     "palettes": [np.asarray(p, np.uint8).tolist() for p in r["pals"]],
                     "tile_pal": res["tile_pal"].tolist(),
                     "palette_usage": res["palette_usage"], "vq": r["vq"], "tiles": res["tiles"],
                     "window_tiles": res.get("window_tiles", 0),
                     "window_x0": res.get("window_x0", 0),
                     "window_y0": res.get("window_y0", 0),
                     "window_x1": res.get("window_x1", 0),
                     "window_y1": res.get("window_y1", 0),
                     "window_count": res.get("window_count", 0),
                     "tilemap": np.asarray(res["tilemap"]).tolist(),
                     "shadow_rows": (["".join("1" if v else "0" for v in row)
                                      for row in res["shadow_mask"]]
                                     if res.get("shadow_mask") is not None else None),
                     "dither": resp_r["dithering"],
                     "bytes_tiles": res["bytes_tiles"], "bytes_map": res["bytes_map"],
                     "de_mean": res["de_mean"], "de_p95": res["de_p95"], "de_max": res["de_max"],
                     "de_perceived": res["de_perceived"],
                     "grid_floor": floor, "image": f"{n}.png", "indexed": f"{n}_idx.png"})
        extra = ("  percebido %.2f" % res["de_perceived"]
                 if res["de_perceived"] < res["de_mean"] - 0.05 else "")
        print(f"  {label:<26} {res['tiles']:>5} tiles  {res['de_mean']:>5.2f} dE "
              f"(+{res['de_mean'] - floor:.2f})  p95 {res['de_p95']:>4.1f}{extra}")

    if len(recipes[0]["pals"]) > 1:
        print("  palette split of sample 1: "
              + " / ".join(str(u) for u in results[0]["palette_usage"]) + " tiles")

    ref = Image.fromarray(rgb)
    crop = best_crop(rgb, results, 96, 64)

    # the samples always use the normal palette; show what the flash variants do
    extras, extra_files = [], []
    r0 = results[0]
    if resp["mode"] in ("highlight", "both") and r0.get("rgb_hl") is not None:
        im = Image.fromarray(r0["rgb_hl"])
        im.save(os.path.join(folder, "variant_highlight.png"))
        extras.append((f"highlight preview (not exported): {r0['hl_tiles']} tiles "
                       f"gain {r0['hl_gain']:.1f} dE, dE {r0['de_mean']:.2f} -> "
                       f"{(r0['de_hl'] or 0):.2f} · {highlight_note(r0['hl_sprites'])}", im))
        print(f"  sample 1 {highlight_note(r0['hl_sprites'])}")
        extra_files.append(("variant_highlight.png", "highlight preview"))

    path = sheet(ref, items, os.path.join(folder, "comparison.jpg"), crop,
                 f"{title} \u00b7 gain x{gain:.2f}", extras=extras)

    open_page = write_open_page(folder, f"samples - {title}",
                                [("comparison.jpg", "comparison")] +
                                [(d["image"], d["label"]) for d in data] + extra_files)
    json.dump({"source": os.path.abspath(a.source), "width": rgb.shape[1], "height": rgb.shape[0],
               "gain": gain, "answers": resp, "seed": a.seed,
               "palette_scope": "tile", "variants": mode_variants(resp["mode"]), "samples": data,
               "link": file_uri(path), "open": file_uri(open_page)},
              open(os.path.join(folder, "samples.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=2)
    print()
    show_link("sheet", path)
    show_link("open", open_page)

    if export_name and not getattr(a, "no_ask", False):
        print()
        while True:
            try:
                txt = input("which sample? (1..4 or A..D, Enter = decide later): ").strip()
            except EOFError:
                txt = ""
            if not txt:
                print("  nothing exported; use 'choose' and 'emit' when you decide.")
                return
            try:
                n = parse_choice(txt)
            except SystemExit:
                print("  answer 1..4 or A..D")
                continue
            destino = os.path.join(os.getcwd(), "res", f"{export_name}.res")
            do_emit(os.path.join(folder, "samples.json"), export_name, destino, resp, n)
            return
    print(f"next: pick a sample and export it (window: Export; console: "
          f"emit --samples \"{os.path.basename(folder)}\" --n 1..4)")
    return data, path, open_page


def cmd_sample(a):
    set_view_height(int(getattr(a, "view_height", None) or 224))
    set_scroll_margin(getattr(a, "scroll_margin", None) or False)
    profile = load_profile()
    bg = parse_fill(getattr(a, "bg_color", None))
    rgb0 = load(a.source, bg)
    h0, w0 = rgb0.shape[:2]
    alpha_note = ""
    if has_alpha(a.source):
        alpha_note = f"  \u00b7  alpha on #{int(bg[0]):02X}{int(bg[1]):02X}{int(bg[2]):02X}"

    # before any question: how many colors and how many tiles the image asks for
    print_preflight(preflight(rgb0))

    resp = ask(a, profile)
    resize_note = ""
    resp["resize"] = resize_text(resp.get("resize"))
    resp["resize_method"] = resize_method(resp.get("resize_method"))
    # v2.13: colour weight of the dither choice (window option; 1 = normal)
    cw_arg = getattr(a, "color_weight", None)
    resp["color_weight"] = set_color_weight(cw_arg if cw_arg is not None
                                            else resp.get("color_weight", 1.0))
    if resp["color_weight"] != 1.0:
        print(f"note: colour weight {resp['color_weight'] * 100:.0f}% (colour against "
              "lightness)")
    # v2.16: dots vs solid colour preference (window option; 0.5 = normal)
    sp_arg = getattr(a, "solid", None)
    resp["solid_pref"] = set_solid_pref(sp_arg if sp_arg is not None
                                        else resp.get("solid_pref", 0.5))
    if resp["solid_pref"] != 0.5:
        print(f"note: solid colour preference {resp['solid_pref'] * 100:.0f}% "
              "(50% = normal; higher draws fewer dots)")
    # v2.17: uniformity between normal and shadow tiles (0 = off)
    un_arg = getattr(a, "uniform", None)
    resp["uniform"] = set_uniform(un_arg if un_arg is not None
                                  else resp.get("uniform", 0.0))
    if resp["uniform"]:
        print(f"note: normal/shadow uniformity {resp['uniform'] * 100:.0f}% (one colour "
              "on both sides of a shadow border, less fidelity)")
    gm_arg = getattr(a, "grey", None)
    resp["grey_mode"] = set_grey_mode(gm_arg if gm_arg is not None
                                      else resp.get("grey_mode", False))
    if resp["grey_mode"]:
        print("note: GREY MODE - colours count only as the grey a monochrome filter "
              "shows (BlastEm levels, Rec.601); view the result through the filter")
    if resp["resize"] != "none":
        rgb0 = resize_to(rgb0, resp["resize"], resp["resize_method"])
        h1, w1 = rgb0.shape[:2]
        if (w1, h1) != (w0, h0):
            resize_note = (f"  \u00b7  resized {w0}x{h0} -> {w1}x{h1}"
                           f" ({resp['resize']}, {resp['resize_method']})")
    rgb0, pad_note = apply_pad(rgb0, a)
    if rgb0.shape[0] % 8 or rgb0.shape[1] % 8:
        raise SystemExit(f"image sides must be multiples of 8: {rgb0.shape[1]}x{rgb0.shape[0]}")

    split = False
    plane_note = ""
    hh, ww = rgb0.shape[:2]
    if hh > PLANE_MAX or ww > PLANE_MAX:
        if getattr(a, "oversize", None):
            plane = a.oversize
            print(f"plane limit: {plane} (from the command line)")
        elif getattr(a, "no_ask", False):
            plane = (profile["preferences"].get("oversize") or "resize")
            print(f"[-no-ask] plane limit: {plane} (stored fallback)")
        else:
            plane = _ask(f"9) {ww}x{hh} is over the {PLANE_MAX}x{PLANE_MAX} plane limit:"
                         " split into segments, resize to fit, or keep the resolution"
                         " (none)?", "resize", ["split", "resize", "none"])
        resp["oversize"] = plane
        if plane == "split":
            split = True
        elif plane == "none":
            plane_note = (f"  \u00b7  kept at {rgb0.shape[1]}x{rgb0.shape[0]}, over the"
                          " 512x512 plane limit (the ROM has to deal with it)")
        else:
            rgb0 = scale_to_fit(rgb0, method=resp["resize_method"])
            rgb0, pad_note = apply_pad(rgb0, a)
            plane_note = f"  \u00b7  shrunk to {rgb0.shape[1]}x{rgb0.shape[0]} (plane limit)"

    gain = parse_gain(getattr(a, "gain", "auto"), rgb0)
    rgb = prepare(rgb0, gain, float(getattr(a, "brightness", 0) or 0))
    resp["gain"] = gain
    resp["brightness"] = float(getattr(a, "brightness", 0) or 0)

    print(f"\nsource: {os.path.basename(a.source)}  {rgb0.shape[1]}x{rgb0.shape[0]}  \u00b7  "
          f"gain x{gain:.2f}{alpha_note}{resize_note}{plane_note}{pad_note}")
    wanted = parse_resize(resp["resize"])
    if wanted and wanted[0] is None and rgb0.shape[1] < RESIZE_W:
        print(f"warning: {rgb0.shape[1]} px wide, narrower than the screen ({RESIZE_W})")
    if wanted and wanted[1] is None and rgb0.shape[0] > RESIZE_H:
        print(f"warning: {rgb0.shape[0]} px tall, taller than the screen ({RESIZE_H});"
              " needs a vertical scroll or a crop")
    # index 0 is always the backdrop: one colour, shared by every palette.
    # The art lives on 1..15, so a plane behind shows through wherever the
    # image uses the backdrop colour. It must be a real MD colour.
    if resp.get("backdrop") == "color" and resp.get("backdrop_rgb"):
        chave = parse_fill(resp["backdrop_rgb"])
    else:
        chave = border_key(rgb)
    # the source colour finds the backdrop pixels; the snapped one goes to CRAM
    resp["view_height"] = WIN_H * 8
    resp["scroll_margin"] = scroll_margin()
    resp["key_src"] = [int(v) for v in np.asarray(chave).reshape(-1)[:3]]
    if resp.get("backdrop") == "color" and resp.get("backdrop_rgb"):
        resp["key_holes"] = True    # the author chose the colour: keep the holes
    else:
        real, _, why = backdrop_is_real(rgb, resp["key_src"], a.source)
        resp["key_holes"] = bool(real)
        if not real:
            print(f"note: border colour not used as transparent ({why}); index 0 "
                  "is still the backdrop colour, but the art keeps every pixel")
    chave = snap_md(np.asarray(chave, np.float64).reshape(1, 1, 3))[0, 0]
    resp["key"] = [int(v) for v in chave]
    resp["sprite"] = transparent_fraction(a.source) > 0.05
    resp["transparency"] = True
    print(f"backdrop: #{int(chave[0]):02X}{int(chave[1]):02X}{int(chave[2]):02X}"
          " -> index 0 of every palette (the VDP always shows the backdrop there)")
    if resp.get("max_tiles"):
        escopo = f"per {view_label()} view" if resp.get("cap_scope") == "view" else "for the whole image"
        print(f"tile cap: {resp['max_tiles']} unique tiles {escopo}")
    print(f"palette: {resp['palettes']} \u00b7 "
          f"{'file ' + resp['palette_file'] if resp['palette_file'] else 'own'}"
          f" \u00b7 {resp['mode']} \u00b7 transparency={'yes' if resp['transparency'] else 'no'}"
          f" \u00b7 {resp['dithering']} \u00b7 per tile")
    print("samples: 1=A fidelity \u00b7 2=B worst case \u00b7 3=C balance worst \u00b7 4=D balance")

    nome_base = os.path.splitext(os.path.basename(a.source))[0]
    # the comparison images go where the tool was run, not into a fixed folder
    # of the project: a subfolder named after the image, so two runs never
    # overwrite each other (use --out . to drop the files right in the cwd)
    raw_folder = os.path.normpath(a.out or os.path.join(os.getcwd(), nome_base))
    folder = (raw_folder if os.path.abspath(raw_folder) == os.getcwd()
              else make_unique_dir(raw_folder))
    os.makedirs(folder, exist_ok=True)
    setattr(a, "actual_out", folder)   # the GUI reads this after cmd_sample
    base = os.path.basename(a.source)

    if not split:
        run_samples(rgb, resp, a, folder, base, export_name=c_name(nome_base))
        return 0

    segs = segments_of(rgb.shape[0], rgb.shape[1])
    print(f"plane limit: {rgb.shape[1]}x{rgb.shape[0]} -> {len(segs)} segment(s)")
    plan = []
    for i, (x0, x1, y0, y1) in enumerate(segs, 1):
        name = f"seg{i:02d}_{x1 - x0}x{y1 - y0}"
        sub = rgb[y0:y1, x0:x1]
        print(f"\n-- segment {i}/{len(segs)}: {x1 - x0}x{y1 - y0} at ({x0},{y0})")
        run_samples(sub, resp, a, os.path.join(folder, name), f"{base} {name}",
                    export_name=c_name(f"{nome_base}_{name}"))
        plan.append({"name": name, "x": x0, "y": y0, "width": x1 - x0, "height": y1 - y0,
                     "folder": os.path.abspath(os.path.join(folder, name))})
    json.dump({"source": os.path.abspath(a.source), "width": rgb.shape[1], "height": rgb.shape[0],
               "plane_max": PLANE_MAX, "segments": plan},
              open(os.path.join(folder, "split.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=2)
    print(f"\nsplit plan: {os.path.join(folder, 'split.json')}")
    return 0


def parse_choice(s):
    s = str(s).strip().upper()
    if s and s in LETTERS:
        return LETTERS.index(s) + 1
    n = int(s)
    if n < 1 or n > 4:
        raise SystemExit("choice must be 1..4 or A..D")
    return n


def cmd_choose(a):
    folder = a.samples
    path = os.path.join(folder, "samples.json") if os.path.isdir(folder) else folder
    data = json.load(open(path, encoding="utf-8"))
    n = parse_choice(a.choice)
    chosen = data["samples"][n - 1]
    json.dump({"folder": os.path.abspath(os.path.dirname(path)), "choice": chosen,
               "answers": data["answers"], "variants": data["variants"]},
              open(os.path.join(os.path.dirname(path), "choice.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=2)

    profile = load_profile()
    p = profile["preferences"]
    p["recipe"] = chosen["recipe"]
    p["palettes"] = data["answers"]["palettes"]
    p["palette_file"] = data["answers"].get("palette_file")
    p["mode"] = data["answers"]["mode"]
    p["transparency"] = data["answers"]["transparency"]
    p["dithering"] = data["answers"]["dithering"]
    p["dither_strength"] = data["answers"].get("dither_strength", DITHER_DEFAULT)
    p["scroll"] = data["answers"].get("scroll", False)
    p["resize"] = data["answers"].get("resize", "none")
    p["resize_method"] = data["answers"].get("resize_method", "nearest")
    p["max_tiles"] = data["answers"].get("max_tiles")
    p["cap_scope"] = data["answers"].get("cap_scope", "image")
    p["oversize"] = data["answers"].get("oversize", "resize")
    p["shadow_clean"] = data["answers"].get("shadow_clean", True)
    p["shadow_contour"] = data["answers"].get("shadow_contour", True)
    if chosen.get("vq"):
        p["vq"] = chosen["vq"]
        p["lambda"] = min(0.9, p.get("lambda", 0.35) + 0.10)
    else:
        p["lambda"] = max(0.05, p.get("lambda", 0.35) - 0.10)
    profile["choices"].append({"source": data["source"], "n": n, "letter": chosen["letter"],
                               "recipe": chosen["recipe"], "tiles": chosen["tiles"],
                               "de_mean": chosen["de_mean"]})
    save_profile(profile)
    print(f"chose {chosen['letter']} ({n}): {chosen['label']} · "
          f"{chosen['tiles']} tiles · dE {chosen['de_mean']:.2f}")
    print(f"stored: recipe={p['recipe']} · lambda={p['lambda']:.2f} · "
          f"{len(profile['choices'])} choice(s); used only when you ask for --no-ask.")
    return 0


def cmd_emit(a):
    path = os.path.join(a.samples, "samples.json") if os.path.isdir(a.samples) else a.samples
    # the samples were made with known answers; v1 asked again (or, with
    # --no-ask, took the stored profile), so the report could name another mode
    answers = json.load(open(path, encoding="utf-8")).get("answers")
    resp = dict(answers) if answers else ask(a, load_profile())
    res = a.res or os.path.join(os.getcwd(), "res", f"{a.name}.res")
    return do_emit(path, a.name, res, resp, a.n)


def do_emit(path, name, res, resp, n_arg=None):
    """Export one sample: indexed image, palettes, .res, map JSON and preview.

    Split out of cmd_emit so the sample flow can call it right after the choice,
    without asking the setup questions a second time.
    """
    data = json.load(open(path, encoding="utf-8"))
    set_view_height(int(data.get("answers", {}).get("view_height") or 240))
    set_scroll_margin(data.get("answers", {}).get("scroll_margin") or False)
    if n_arg:
        n = parse_choice(n_arg)
        chosen = data["samples"][n - 1]
    else:
        chosen = json.load(open(os.path.join(os.path.dirname(path), "choice.json"),
                                encoding="utf-8"))["choice"]
        n = chosen["n"]
    im = Image.open(os.path.join(os.path.dirname(path), chosen["indexed"]))
    assert im.mode == "P", "the sample PNG should be indexed"

    # Measure the exported 4-bit indices (palette and priority are map
    # attributes). Doing it here also fixes older samples.json files that were
    # written before the sliding 320x240 measurement existed.
    med = window_peak_of(np.array(im, np.uint8) & 0x0F)
    chosen = dict(chosen)
    front = None
    if chosen.get("front_indexed"):         # v2.19: plane A, an image of its own
        front = Image.open(os.path.join(os.path.dirname(path), chosen["front_indexed"]))
        med = two_plane_peak(np.array(im, np.uint8) & 0x0F,
                             np.array(front, np.uint8) & 0x0F)
    chosen["window_tiles"] = med[0]
    chosen["window_x0"], chosen["window_y0"] = med[1] * 8, med[2] * 8
    chosen["window_x1"], chosen["window_y1"] = med[3] * 8, med[4] * 8
    chosen["window_count"] = med[5]

    res_dir = os.path.dirname(res)
    os.makedirs(res_dir, exist_ok=True)
    png = os.path.join(res_dir, f"{name}16.png")
    im.save(png)
    if front is not None:
        front.save(os.path.join(res_dir, f"{name}_front16.png"))

    pals = [np.asarray(p, np.uint8) for p in chosen["palettes"]]
    for i, pal in enumerate(pals):
        with open(os.path.join(res_dir, f"{name}_pal{i}.pal"), "w",
                  encoding="ascii", newline="") as f:
            f.write("JASC-PAL\r\n0100\r\n%d\r\n" % len(pal))
            for c in pal:
                f.write(f"{int(c[0])} {int(c[1])} {int(c[2])}\r\n")

    # shadow/highlight are not spare palettes: the VDP applies them to the same
    # CRAM. Shadow is the tile priority bit, already carried by the PNG (bit 7).
    lines = []
    for i in range(len(pals)):
        lines.append(f'PALETTE {name}_pal{i} "{name}_pal{i}.pal"')
    lines.append(f'IMAGE {name} "{name}16.png" BEST ALL')
    if front is not None:
        lines.append(f'IMAGE {name}_front "{name}_front16.png" BEST ALL')
    open(res, "w", encoding="utf-8", newline="\n").write("\n".join(lines) + "\n")

    c0 = np.asarray(pals[0][0], np.uint8)   # index 0: the shared backdrop
    n0 = [_nivel(int(v)) for v in c0]       # exact 3-bit levels of the MD colour
    vdp = (n0[0] << 1) | (n0[1] << 5) | (n0[2] << 9)
    report = [f"# {name}", ""]
    if data.get("link"):
        report += [f"[comparison sheet]({data['link']})", ""]
    report += [f"sample {n} ({chosen['letter']}): {chosen['label']}",
               f"tiles: {chosen['tiles']} ({chosen['bytes_tiles']} B) + map {chosen['bytes_map']} B",
               f"dE mean {chosen['de_mean']:.2f} · p95 {chosen['de_p95']:.2f}", ""]
    resp_emit = data.get("answers", {})
    win_w = chosen.get("window_x1", 0) - chosen.get("window_x0", 0)
    win_h = chosen.get("window_y1", 0) - chosen.get("window_y0", 0)
    win_w = win_w or 320
    win_h = win_h or WIN_H * 8
    report += ["## tile measurement", "",
               f"- window: {win_w}x{win_h} px ({win_w // 8}x{win_h // 8} tiles)",
               "- step: 8 px (1 tile) on both axes, from the top to the last complete window",
               f"- windows checked: {chosen.get('window_count', 0)}",
               "- dedup: identical or mirrored tiles (H, V and HV) count once; the "
               "comparison uses the 4-bit colour indices only (palette and "
               "normal/shadow priority are map attributes, not part of the drawing)",
               f"- peak: {chosen.get('window_tiles', 0)} unique tiles at "
               f"x={chosen.get('window_x0', 0)}..{chosen.get('window_x1', 0)} px, "
               f"y={chosen.get('window_y0', 0)}..{chosen.get('window_y1', 0)} px "
               "(end exclusive)",
               f"- whole image: {chosen['tiles']} unique tiles"]
    if front is not None:
        report += [f"- two planes: {chosen['back_tiles']} tiles of the back image + "
                   f"{chosen['front_tiles']} of the front one (its empty tile included)"]
    if (resp_emit.get("cap_scope") == "view" and resp_emit.get("max_tiles")
            and not (front is not None and resp_emit.get("cap_auto"))):
        dentro = chosen.get("window_tiles", 0) <= resp_emit["max_tiles"]
        report += [f"- tile cap: {resp_emit['max_tiles']} per 320x240 view — "
                   + ("respected in every window" if dentro else "NOT respected")]
    report += [""]
    report += ["## palettes", ""]
    for i, pal in enumerate(pals):
        report.append(f"### palette {i}")
        for j, c in enumerate(pal):
            report.append(f"- {j:2d}: #{int(c[0]):02X}{int(c[1]):02X}{int(c[2]):02X}")
    if chosen.get("shadow_rows"):
        # v2.10: the priority bit that darkens a tile also decides what is drawn
        # in front, and S/H mode turns two sprite colours into operators
        report += ["", "## shadow in the game", "",
                   "Shadow is the tile priority bit, and that bit does more than darken:",
                   "",
                   "- **Sprites:** the normal tiles of this image are HIGH priority, so they "
                   "are drawn over every LOW priority sprite. Give the sprites that fly over "
                   "this background high priority. Low priority sprites over a shadow tile "
                   "are darkened too.",
                   "- **The other plane:** a pixel is only darkened where plane A and plane B "
                   "are both low priority there. A high priority tile on the other plane "
                   "(a HUD, a foreground) turns the shadow off under it. If this image goes "
                   "on plane B, its normal (high priority) tiles are drawn over the low "
                   "priority tiles of plane A.",
                   "- **PAL3 colours 14 and 15 on sprites:** with shadow/highlight on they are "
                   "not drawn as colours. A sprite pixel of PAL3 colour 14 highlights what "
                   "is under it, colour 15 shadows it. Do not use them as colours in "
                   "sprites; colour 15 can be used on purpose to shadow pixel by pixel, "
                   "finer than the 8x8 tiles.",
                   "- **Backdrop:** index 0 on a shadow tile shows the backdrop at half "
                   "brightness."]
    if front is not None:
        report += ["", "## two planes", "",
                   f"This background uses BOTH planes: `{name}` on plane B (a complete "
                   f"picture by itself) and `{name}_front` on plane A, over it. Where the "
                   "front image has index 0 the back one shows, so a tile position can show "
                   f"the colours of two palettes. {chosen['front_cells']} positions do it.",
                   "",
                   "- Both images use the same palettes.",
                   "- Scroll the two planes by the same amount, always.",
                   "- Plane A is taken: a HUD can go on the window plane or on sprites.",
                   "- Empty tiles of the front image are low priority; the others have the "
                   "priority of the tile behind them, so the shadow (when used) falls on "
                   "both. Keep that if you edit the map.",
                   f"- The tiles of the two images must be in video memory together: "
                   f"{chosen.get('window_tiles', 0)} in the worst view. With this "
                   f"plane size SGDK leaves room for {tile_room(*im.size)} below the "
                   "maps, and the font (96 tiles) and the sprite engine take theirs "
                   "from the end of that same room. For a game with sprites, type a "
                   "tile cap in the Sweep: it counts the two planes."]
        if chosen["tiles"] > tile_room(*im.size):
            report.append(f"- WARNING: the whole picture has {chosen['tiles']} tiles, "
                          "more than that. The code below loads all of them, so the "
                          "maps are written over the last ones: use a lower tile cap "
                          "or load the tiles as the picture scrolls.")
    # ---- the C side: plane A only, window off, free scroll on the pad
    img_w, img_h = im.size
    tiles_w, tiles_h = (img_w + 7) // 8, (img_h + 7) // 8
    plane_w = 64 if tiles_w > 32 else 32
    plane_h = 64 if tiles_h > 32 else 32
    max_sx, max_sy = max(0, img_w - 320), max(0, img_h - 224)

    report += ["", "## C", "",
               f"{img_w}x{img_h} px = {tiles_w}x{tiles_h} tiles, plane {plane_w}x{plane_h}.",
               ("The back image goes on plane B and the front one on plane A; the "
                "window plane stays off." if front is not None else
                "The image goes on plane A only: the window plane stays off and plane B "
                "is left empty."), ""]
    if max_sx or max_sy:
        pans = ([f"{max_sx} px across"] if max_sx else []) + \
               ([f"{max_sy} px down"] if max_sy else [])
        report += [f"Bigger than the 320x224 display, so the pad pans it freely: "
                   f"up to {' and '.join(pans)}.", ""]
    if tiles_w > 64 or tiles_h > 64:
        report += [f"ATENCAO: {tiles_w}x{tiles_h} tiles do not fit one plane (at most "
                   "64x64 tiles = 512x512 px). Split or resize the image.", ""]
    report += ["```c", f"extern const Image {name};"]
    if front is not None:
        report.append(f"extern const Image {name}_front;")
    for i in range(len(pals)):
        report.append(f"extern const Palette {name}_pal{i};")
    report += [
        "",
        f"#define IMG_W  {img_w}",
        f"#define IMG_H  {img_h}",
        f"#define MAX_SX {max_sx:<4}       // 0 when the image fits the 320 px of the screen",
        f"#define MAX_SY {max_sy:<4}       // 0 when the image fits the 224 px of the screen",
        "",
        "int main(bool hardReset)",
        "{",
        "    s16 sx = 0, sy = 0;",
        "    u16 joy;",
        "",
        "    VDP_setScreenWidth320();",
        "    VDP_setScreenHeight224();",
        "",
        "    // nothing is ever drawn on the window plane",
        "    VDP_setWindowOff();",
        "",
        f"    // backdrop: #{int(c0[0]):02X}{int(c0[1]):02X}{int(c0[2]):02X}"
        f" = CRAM 0x{vdp:04X}, index 0 of every palette.",
        "    // A plane behind this one shows through wherever the art uses index 0.",
        "    VDP_setBackgroundColor(0);",
        "",
        f"    VDP_setPlaneSize({plane_w}, {plane_h}, TRUE);",
        "    VDP_clearPlane(BG_A, TRUE);",
        "",
        f"    VDP_drawImageEx({'BG_A' if front is None else 'BG_B'}, &{name},",
        "                    TILE_ATTR_FULL(PAL0, FALSE, FALSE, FALSE, TILE_USER_INDEX),",
        "                    0, 0, FALSE, TRUE);",
    ]
    if front is not None:
        report += [
            "    // the second palette of the tiles that have two, over the back image",
            f"    VDP_drawImageEx(BG_A, &{name}_front,",
            "                    TILE_ATTR_FULL(PAL0, FALSE, FALSE, FALSE,",
            f"                                   TILE_USER_INDEX + {name}.tileset->numTile),",
            "                    0, 0, FALSE, TRUE);",
        ]
    report.append("")
    for i in range(len(pals)):
        report.append(f"    PAL_setPalette(PAL{i}, {name}_pal{i}.data, DMA);")
    shadow_rows = chosen.get("shadow_rows")
    if shadow_rows:
        n_sh = sum(r.count("1") for r in shadow_rows)
        report += ["",
                   f"    // {n_sh} tiles are marked LOW priority in the map (PNG bit 7),",
                   "    // so the shadow/highlight circuit darkens exactly those tiles.",
                   "    // Highlight would need a sprite pixel of PAL3 index 14: it is not",
                   "    // encoded here, because a plane tile has no highlight attribute.",
                   "    // NOTE: with shadow/highlight on, the backdrop (index 0) is also",
                   "    // shown at half brightness, and so is every low priority pixel",
                   "    // of plane B and of the sprites.",
                   "    // The normal tiles are HIGH priority, so they also draw over low",
                   "    // priority sprites: give your sprites high priority. A pixel is",
                   "    // only darkened where plane A and plane B are both low priority,",
                   "    // so keep plane B empty or low priority over this image. On",
                   "    // sprites, PAL3 colours 14 and 15 stop being colours: 14",
                   "    // highlights and 15 shadows what is under them (see the report).",
                   "    VDP_setHilightShadow(TRUE);"]
    elif resp["mode"] in ("highlight", "both"):
        report += ["",
                   "    // highlight is measured but not encoded: on hardware it needs a",
                   "    // sprite pixel of PAL3 index 14 over the area (see the report)."]
    report += [
        "",
        "    while (TRUE)",
        "    {",
        "        joy = JOY_readJoypad(JOY_1);",
        "        if (joy & BUTTON_LEFT)  sx -= 2;",
        "        if (joy & BUTTON_RIGHT) sx += 2;",
        "        if (joy & BUTTON_UP)    sy -= 2;",
        "        if (joy & BUTTON_DOWN)  sy += 2;",
        "        if (sx < 0)      sx = 0;",
        "        if (sx > MAX_SX) sx = MAX_SX;",
        "        if (sy < 0)      sy = 0;",
        "        if (sy > MAX_SY) sy = MAX_SY;",
        "",
        "        // the VDP pushes the plane content right by the scroll value, so the",
        "        // camera only pans right when the value is negative",
        "        VDP_setHorizontalScroll(BG_A, -sx);",
        "        VDP_setVerticalScroll(BG_A, sy);",
    ]
    if front is not None:
        report += ["        VDP_setHorizontalScroll(BG_B, -sx);",
                   "        VDP_setVerticalScroll(BG_B, sy);"]
    report += [
        "",
        "        SYS_doVBlankProcess();",
        "    }",
        "    return 0;",
        "}",
        "```", ""]
    report += ["", "## files", "",
               f"- `{name}16.png` - indexed image: bits 0-3 colour, 4-5 palette, "
               "7 priority (0 = the VDP darkens that tile). Colours are the base "
               "palettes, never pre-darkened.",
               f"- `{name}_pal0..{len(pals) - 1}.pal` - the base palettes. Index 0 "
               f"is the same everywhere: #{int(c0[0]):02X}{int(c0[1]):02X}{int(c0[2]):02X}"
               f" (CRAM 0x{vdp:04X}); indices 1-15 are the palette's own 15 colours.",
               f"- `{name}.res` - rescomp resource.",
               *([f"- `{name}_front16.png`, `{name}_front_map.json` - the image of plane "
                  "A and its map, same format and same palettes."]
                 if front is not None else []),
               f"- `{name}_map.json` - palette and normal/shadow for every tile "
               "position (row-major). The same drawing may be normal in one place "
               "and shadow in another, so this is per position.",
               f"- `{name}_preview.png` - RGB preview of what the result shows.",
               "",
               f"Backdrop: #{int(c0[0]):02X}{int(c0[1]):02X}{int(c0[2]):02X}"
               f" (CRAM 0x{vdp:04X}) at index 0 of all {len(pals)} palettes. The "
               "VDP always shows the backdrop where a plane pixel is index 0, so "
               "this is the colour to set as the backdrop - and any plane behind "
               "will show through there.",
               ""]
    open(os.path.join(os.path.dirname(path), "report.md"), "w", encoding="utf-8").write("\n".join(report))

    show_link("png", png)
    show_link("res", res)

    # map by position: palette and normal/shadow for every cell. The shadow is a
    # property of the position, not of the drawing: the same tile can be normal
    # in one place and shadowed in another.
    tp = chosen.get("tile_pal")
    if tp:
        nh, nw = len(tp), len(tp[0])
        sh = chosen.get("shadow_rows")
        sh_flat = "".join(sh) if sh else "0" * (nh * nw)
        mapa = {
            "image": name,
            "tile_w": nw,
            "tile_h": nh,
            "palettes": len(pals),
            "backdrop_rgb": f"#{int(c0[0]):02X}{int(c0[1]):02X}{int(c0[2]):02X}",
            "backdrop_cram": f"0x{vdp:04X}",
            "pal": "".join(str(int(v)) for row in tp for v in row),
            "shadow": sh_flat,
            "note": ("row-major: index = y * tile_w + x. 'pal' is the palette "
                     "digit of the tile, 'shadow' is 1 where the VDP must darken "
                     "it (low priority). The same tile may appear normal in one "
                     "place and shadow in another, so both are per position. "
                     "Index 0 of every palette is the backdrop colour; a plane "
                     "behind shows through where the art uses index 0."),
        }
        mapa_path = os.path.join(res_dir, f"{name}_map.json")
        with open(mapa_path, "w", encoding="utf-8") as f:
            json.dump(mapa, f, ensure_ascii=False, indent=1)
        show_link("map", mapa_path)
        if front is not None:
            used = "".join(chosen["front_used"])
            mapa2 = dict(mapa, image=f"{name}_front", back=name,
                         pal="".join(str(int(v)) for row in chosen["front_pal"] for v in row),
                         shadow="".join("1" if s == "1" and o == "1" else "0"
                                        for s, o in zip(sh_flat, used)),
                         used=used,
                         note=mapa["note"] + " This is plane A, over the image in 'back'; "
                         "'used' is 1 where the tile has something drawn.")
            with open(os.path.join(res_dir, f"{name}_front_map.json"), "w",
                      encoding="utf-8") as f:
                json.dump(mapa2, f, ensure_ascii=False, indent=1)

    # the RGB preview of the chosen sample, next to the export
    prev = os.path.join(os.path.dirname(path), chosen.get("image", ""))
    if os.path.exists(prev):
        destino = os.path.join(res_dir, f"{name}_preview.png")
        shutil.copyfile(prev, destino)
        show_link("preview", destino)

    print(f"palettes: {len(pals)} \u00b7 mode: {resp['mode']}"
          + (" \u00b7 shadow per tile written into the map" if chosen.get("shadow_rows") else "")
          + (" \u00b7 highlight measured only" if resp["mode"] in ("highlight", "both") else ""))
    return 0


# --------------------------------------------------------------------------
# measure (period and texture)
# --------------------------------------------------------------------------
def guess_scale(imgs, m):
    best, found = None, 1.0
    candidates = []
    for i in range(len(imgs) - 1):
        d = (m[i + 1][0] - m[i][0], m[i + 1][1] - m[i][1])
        if abs(d[0]) + abs(d[1]) < 8:
            continue
        a, b = imgs[i].astype(np.int16), imgs[i + 1].astype(np.int16)
        h, w = a.shape[:2]
        for s in (0.25, 0.5, 0.75, 1.0, 1.5, 2.0):
            sx, sy = -int(round(d[0] * s)), -int(round(d[1] * s))
            if abs(sx) >= w or abs(sy) >= h:
                continue
            x0, x1 = max(0, -sx), min(w, w - sx)
            y0, y1 = max(0, -sy), min(h, h - sy)
            if x1 - x0 < 32 or y1 - y0 < 32:
                continue
            e = float(np.abs(a[y0:y1, x0:x1] - b[y0 + sy:y1 + sy, x0 + sx:x1 + sx]).mean())
            candidates.append((e, s))
        if candidates:
            break
    if candidates:
        # a periodic texture ties many scales: prefer the one closest to 1
        e_min = min(c[0] for c in candidates)
        good = [c for c in candidates if c[0] <= e_min + 0.25]
        best, found = min(good, key=lambda c: (abs(np.log2(c[1])), c[0]))
    return found, best


def build_canvas(imgs, m, s):
    if any(im.shape != imgs[0].shape for im in imgs):
        raise SystemExit("all photos must have the same size")
    h, w = imgs[0].shape[:2]
    xs = [mi[0] * s for mi in m]
    ys = [mi[1] * s for mi in m]
    x0, y0 = int(np.floor(min(xs))), int(np.floor(min(ys)))
    W = int(np.ceil(max(xs) + w)) - x0 + 1
    H = int(np.ceil(max(ys) + h)) - y0 + 1
    total = np.zeros((H, W, 3), np.float64)
    count = np.zeros((H, W), np.float64)
    for im, xi, yi in zip(imgs, xs, ys):
        x, y = int(round(xi)) - x0, int(round(yi)) - y0
        total[y:y + h, x:x + w] += im
        count[y:y + h, x:x + w] += 1
    valid = count > 0
    canvas = np.zeros((H, W, 3), np.uint8)
    canvas[valid] = (total[valid] / count[valid][:, None]).astype(np.uint8)
    return canvas, count, (x0, y0)


def period_error(canvas, count, axis, p):
    if axis == 0:
        a, b = canvas[:, :-p], canvas[:, p:]
        ma, mb = count[:, :-p] > 0, count[:, p:] > 0
    else:
        a, b = canvas[:-p], canvas[p:]
        ma, mb = count[:-p] > 0, count[p:] > 0
    ok = ma & mb
    if ok.sum() < 0.25 * ok.size:
        return None
    return float(np.abs(a[ok].astype(np.int16) - b[ok].astype(np.int16)).mean())


def find_period(canvas, count, step=4):
    result = {}
    for axis, size in ((0, canvas.shape[1]), (1, canvas.shape[0])):
        cand = []
        for p in range(8, size // 2, step):
            e = period_error(canvas, count, axis, p)
            if e is not None:
                cand.append((e, p))
        cand.sort()
        fine = []
        for e, p in cand[:3]:
            for pp in range(max(8, p - step + 1), p + step):
                ee = period_error(canvas, count, axis, pp)
                if ee is not None:
                    fine.append((ee, pp))
        fine.sort()
        result["x" if axis == 0 else "y"] = {"best": fine[0][1] if fine else None,
                                             "error": fine[0][0] if fine else None,
                                             "top5": [{"p": p, "error": round(e, 2)} for e, p in fine[:5]]}
    return result


def cmd_measure(a):
    photos = sorted(glob.glob(os.path.join(a.photos, "*.png")))
    if not photos:
        raise SystemExit("no photos in the folder")
    lines = [l.split() for l in open(a.grid, encoding="utf-8")
             if l.strip() and not l.lstrip().startswith("#")]
    m = [(int(l[1]), int(l[2])) for l in lines[-len(photos):]]
    photos = photos[:len(m)]
    imgs = [load(f) for f in photos]
    if not getattr(a, "no_pad", False):
        fill = parse_fill(getattr(a, "pad_color", None))
        imgs = [pad8(im, fill)[0] for im in imgs]
    s, e = (guess_scale(imgs, m) if a.scale == "auto" else (float(a.scale), None))
    print(f"scale: {s} px/unit" + (f" (error {e:.2f})" if e is not None else ""))
    canvas, count, origin = build_canvas(imgs, m, s)
    per = find_period(canvas, count, a.step)
    print(f"texture: {canvas.shape[1]}x{canvas.shape[0]}  coverage {100 * (count > 0).mean():.0f}%")
    print(f"period X: {per['x']['best']} (error {per['x']['error']:.2f}) · "
          f"Y: {per['y']['best']} (error {per['y']['error']:.2f})")
    raw_folder = os.path.normpath(a.out or os.path.join(os.path.dirname(a.photos), "measured"))
    folder = (raw_folder if os.path.abspath(raw_folder) == os.getcwd()
              else make_unique_dir(raw_folder))
    os.makedirs(folder, exist_ok=True)
    Image.fromarray(canvas).save(os.path.join(folder, "texture.png"))
    cov = np.zeros_like(canvas)
    cov[count > 0] = 255
    Image.fromarray(cov).save(os.path.join(folder, "coverage.png"))
    json.dump({"scale": s, "origin": origin, "period": per,
               "texture": list(canvas.shape[1::-1]), "photos": [os.path.basename(f) for f in photos]},
              open(os.path.join(folder, "measured.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=2)
    show_link("texture", os.path.join(folder, "texture.png"))
    show_link("measured", os.path.join(folder, "measured.json"))
    return 0


# --------------------------------------------------------------------------
# selftest
# --------------------------------------------------------------------------
def selftest():
    ok = 0
    for v in LEVELS:
        c = np.array([[[v, v, v]]], np.uint8)
        assert np.array_equal(snap_md(c), c), v
    print("ok 1: the 8 MD levels snap to themselves (rescomp converts with no loss)")
    ok += 1

    PX, PY = 96, 64
    rnd = np.random.default_rng(7)
    base = np.zeros((PY, PX, 3), np.uint8)
    yy, xx = np.mgrid[0:PY, 0:PX]
    # a single dark-brown family, like the wall: 16 colors can handle it
    t = np.clip(0.5 + 0.45 * np.sin(xx / 11.0) * np.cos(yy / 7.0)
                + 0.10 * np.sin((xx + 2 * yy) / 5.0), 0, 1)
    base[..., 0] = (40 + 170 * t).astype(np.uint8)
    base[..., 1] = (25 + 140 * t).astype(np.uint8)
    base[..., 2] = (15 + 110 * t).astype(np.uint8)
    for _ in range(40):
        x, y = int(rnd.integers(0, PX - 8)), int(rnd.integers(0, PY - 8))
        v = float(rnd.uniform(0.15, 0.95))
        base[y:y + 6, x:x + 6] = (np.array([40, 25, 15]) + np.array([170, 140, 110]) * v).astype(np.uint8)
    big = np.tile(base, (8, 8, 1))

    pos = [(0, 0), (128, 0), (256, 0), (0, 96), (128, 96), (256, 96),
           (64, 48), (192, 48), (320, 48)]
    imgs = [big[y:y + 224, x:x + 352] for x, y in pos]
    s, e = guess_scale(imgs, pos)
    assert abs(s - 1.0) < 1e-6, s
    canvas, count, _ = build_canvas(imgs, pos, s)
    per = find_period(canvas, count, 4)
    assert per["x"]["best"] == PX, per["x"]
    assert per["y"]["best"] == PY, per["y"]
    print(f"ok 2: period found {per['x']['best']}x{per['y']['best']} (expected {PX}x{PY})")
    ok += 1

    rgb = big[:224, :352].copy()
    resp = {"palettes": 1, "transparency": False, "dithering": "none", "mode": "normal",
            "palette_file": None}
    bands = bands_of(rgb.shape[0], 1)
    pals = palettes_per_band(rgb, resp, bands, None, 3)
    m = metrics(rgb, build(rgb, pals, resp)["rgb"])
    grid_error = metrics(rgb, snap_md(rgb))["de_mean"]
    assert m["de_mean"] < grid_error + 0.5, (m, grid_error)
    print(f"ok 3: 16 colors, dE mean {m['de_mean']:.2f} "
          f"(the MD grid alone already costs {grid_error:.2f})")
    ok += 1

    res = build(rgb, pals, resp)
    uniq, tilemap = res["uniq"], res["tilemap"]
    rec = rebuild(uniq, tilemap, *res["idx"].shape)
    assert np.array_equal(rec, res["idx"])
    print(f"ok 4: {res['idx'].shape[0] // 8 * res['idx'].shape[1] // 8} tiles -> {len(uniq)} unique, "
          f"exact rebuild")
    ok += 1

    target = max(8, int(len(uniq) * 0.5))
    idx2, tp2 = reduce_tiles(res["idx"], pals, res["tile_pal"], target, 5)
    uniq2, _ = dedup(to_tiles(idx2))
    assert len(uniq2) <= target, (len(uniq2), target)
    m2 = metrics(rgb, np.asarray(pals, np.uint8)[np.repeat(np.repeat(tp2, 8, 0), 8, 1), idx2])
    assert m2["de_mean"] < 12.0, m2
    print(f"ok 5: VQ {len(uniq)} -> {len(uniq2)} tiles (target {target}), dE {m2['de_mean']:.2f}")
    ok += 1

    for mode in DITHERS:
        r = dict(resp, dithering=mode)
        i, _ = paint(rgb, pals, r, bands)
        assert i.shape == res["idx"].shape and i.max() < 16
    print("ok 6: all dithering modes run and stay inside the palette")
    ok += 1

    resp2 = dict(resp, palettes=2, dithering="none")
    b2 = bands_of(rgb.shape[0], 2)
    p_band = palettes_per_band(rgb, resp2, b2, None, 9)
    i_band, bt = paint(rgb, p_band, resp2, b2)
    de_band = metrics(rgb, np.asarray(p_band, np.uint8)[
        np.repeat(bt, 8, 0)[:, None], i_band])["de_mean"]
    p2, _, tp2 = optimize_palettes(rgb, resp2, 9)
    r2 = build(rgb, p2, resp2)
    assert len(p2) == 2 and r2["tile_pal"].shape == (rgb.shape[0] // 8, rgb.shape[1] // 8)
    assert r2["de_mean"] <= de_band + 0.05, (r2["de_mean"], de_band)
    usage = np.bincount(tp2.reshape(-1), minlength=2).tolist()
    print(f"ok 7: palettes per tile {usage}, dE {r2['de_mean']:.2f} "
          f"(bands gave {de_band:.2f})")
    ok += 1

    # ---- v2 regressions -------------------------------------------------
    for H in (HALFTONE8, HALFTONE4):
        q = H.shape[0] // 2
        assert sorted(H.ravel().tolist()) == list(range(H.size))
        diag = H[:q, :q].mean() + H[q:, q:].mean()
        anti = H[:q, q:].mean() + H[q:, :q].mean()
        assert diag < anti, (diag, anti)
    print("ok 8: halftone is a 0..63 permutation with the dots on the diagonal")
    ok += 1

    greys = np.array([[0, 0, 0], [87, 87, 87], [144, 144, 144], [255, 255, 255]], np.uint8)
    lp = rgb_to_lab(greys.astype(np.float64))
    flatg = np.full((64, 64, 3), 115, np.uint8)
    labg = rgb_to_lab(flatg.reshape(-1, 3).astype(np.float64))
    for name, fn in (("riemersma", lambda: _riemersma(labg, lp, (64, 64), 1.0)),
                     ("floyd", lambda: floyd(labg, lp, (64, 64), 1.0))):
        o = fn()
        used = set(np.unique(o).tolist())
        assert used <= {1, 2}, (name, used)
        mean = lp[o.ravel()].mean(0)
        assert abs(mean[0] - labg[0, 0]) < 2.0, (name, mean, labg[0])
    print("ok 9: riemersma and floyd on a flat grey use only the two neighbours, "
          "mean on target")
    ok += 1

    img = np.full((16, 16, 3), 250, np.uint8)
    img[4:12, 4:12] = (40, 60, 160)
    r_key = {"key": [255, 255, 255], "key_src": [int(v) for v in border_key(img)]}
    assert int(backdrop_mask(img, r_key).sum()) == 16 * 16 - 64
    print("ok 10: a 250,250,250 border is found as backdrop (snapped key 255)")
    ok += 1

    sp = shadow_palette(np.array([[255, 255, 255]], np.uint8))[0]
    hp = highlight_palette(np.array([[144, 144, 144]], np.uint8))[0]
    assert tuple(sp) == (130, 130, 130) and tuple(hp) == (187, 187, 187), (sp, hp)
    print("ok 11: shadow 255 -> 130, highlight 144 -> 187 (15-step DAC)")
    ok += 1

    rr = np.random.default_rng(3)
    big_idx = np.repeat(np.repeat(rr.integers(1, 16, (64, 100)), 4, 0), 4, 1).astype(np.uint8)
    tp0 = np.zeros((big_idx.shape[0] // 8, big_idx.shape[1] // 8), np.uint8)
    gp = [np.vstack([[[0, 0, 0]], MD_GRID_RGB[::34][:15]]).astype(np.uint8)]
    before = max_window_tiles(big_idx)
    budget = int(before * 0.5)
    for name, fn in (("global", reduce_tiles_windows), ("local", reduce_tiles_windows_local)):
        ri, _ = fn(big_idx, gp, tp0, budget, 1)
        peak = max_window_tiles(ri)
        assert peak <= budget, (name, peak, budget)
        assert peak >= 0.8 * budget, (name, peak, budget)
        ok += 1
        print(f"ok {ok}: {name} view reduction {before} -> {peak} (cap {budget})")

    # mirrored copies must survive a reduction that has nothing to cut
    base_t = rr.integers(1, 16, (8, 8)).astype(np.uint8)
    row = np.concatenate([base_t, base_t[:, ::-1], base_t[::-1], base_t[::-1, ::-1]], 1)
    mir = np.tile(row, (4, 2))
    tpm = np.zeros((mir.shape[0] // 8, mir.shape[1] // 8), np.uint8)
    out_m, _ = reduce_tiles_windows(mir, gp, tpm, 64, 0)
    assert np.array_equal(out_m, mir), "mirrored tiles changed with nothing to merge"
    ok += 1
    print(f"ok {ok}: mirrored tiles come back mirrored")

    # a merge is judged in the palette of the position that gets replaced:
    # flat index 2 is blue in palette 0 and white in palette 1
    p0 = np.array([[0, 0, 0]] * 16, np.uint8)
    p1 = p0.copy()
    p0[2], p0[3], p1[2] = (52, 87, 206), (52, 87, 172), (255, 255, 255)
    # flat 3 (blue, palette 0) is the common one; flat 2 sits in palette 1,
    # where index 3 is black. Keeping the common drawing would paint the
    # palette 1 tiles black; the right merge keeps flat 2 (blue in palette 0).
    tl = np.zeros((16, 24), np.uint8)
    tl[:, :16], tl[:, 16:] = 3, 2
    tpx = np.array([[0, 0, 1], [0, 0, 1]], np.uint8)
    outx, _ = reduce_tiles_windows(tl, [p0, p1], tpx, 1, 0)
    assert max_window_tiles(outx) <= 1
    assert (outx == 2).all(), "merge ignored the palette of the replaced position"
    ok += 1
    print(f"ok {ok}: merges are judged in the palette of the replaced position")

    import tempfile
    pp = [np.tile(np.array([[10 * (p + 1), 0, 0]], np.uint8), (16, 1)) for p in range(2)]
    ii = np.ones((8, 16), np.uint8)
    tpp = np.array([[0, 1]], np.uint8)
    with tempfile.TemporaryDirectory() as td:
        fp = os.path.join(td, "t.png")
        write_indexed_png(ii, pp, fp, tpp)
        with Image.open(fp) as im_t:
            back = np.asarray(im_t.convert("RGB"))
    assert tuple(back[0, 0]) == (10, 0, 0) and tuple(back[0, 15]) == (20, 0, 0), back[0]
    ok += 1
    print(f"ok {ok}: indexed PNG shows every palette, priority bit included")

    rd = dict(resp, dithering="floyd")
    rb = build(rgb, pals, rd)
    assert rb["de_perceived"] < rb["de_mean"], (rb["de_perceived"], rb["de_mean"])
    ok += 1
    print(f"ok {ok}: perceived dE {rb['de_perceived']:.2f} < raw {rb['de_mean']:.2f} "
          "with dithering")

    # shadow planned with the palettes: a picture with a bright half and the
    # same detail at half brightness. 1 palette cannot hold both sets of tones;
    # planned shadow draws the dark half with the shadowed copy of the bright
    # colours, so it must beat the old "decide at the end" shadow clearly.
    rng = np.random.default_rng(3)
    cols15 = MD_GRID_RGB.astype(np.uint8)[rng.choice(len(MD_GRID_RGB), 15, replace=False)]
    pick = rng.integers(0, 15, (4, 16, 2))
    tiles_b = np.zeros((4, 16, 8, 8, 3), np.uint8)
    tiles_b[:, :, :, :4] = cols15[pick[..., 0]][:, :, None, None]
    tiles_b[:, :, :, 4:] = cols15[pick[..., 1]][:, :, None, None]
    bright = tiles_b.transpose(0, 2, 1, 3, 4).reshape(32, 128, 3)
    pic = np.vstack([bright, shadow_palette(bright.reshape(-1, 3)).reshape(32, 128, 3)])
    rs = dict(palettes=1, palette_file=None, transparency=False, dithering="none",
              dither_strength="balanced", cap_scope="image", key=None, key_src=None)
    errs = {}
    for nome, extra in (("late", dict(mode="shadow", shadow_late=True)),
                        ("plan", dict(mode="shadow"))):
        rr = dict(rs, **extra)
        pp1, _, _ = optimize_palettes(pic, rr, 0, rounds=2)
        errs[nome] = build(pic, pp1, rr)
    sm = errs["plan"]["shadow_mask"]
    assert sm is not None and sm[4:].mean() > 0.7, "dark half not drawn in shadow"
    assert errs["plan"]["de_mean"] < 0.8 * errs["late"]["de_mean"], (
        errs["plan"]["de_mean"], errs["late"]["de_mean"])
    assert errs["plan"]["tile_pal"].max() < 1, "effective palette leaked out"
    ok += 1
    print(f"ok {ok}: planned shadow dE {errs['plan']['de_mean']:.2f} < late "
          f"{errs['late']['de_mean']:.2f}, {int(sm.sum())} shadow tiles")

    # highlight: a sprite over a shadow tile only cancels the shadow, the
    # exported dE never includes the highlight, and the sprite count covers a
    # 5x5 tile block with 4 sprites (4x4, 1x4, 4x1, 1x1)
    hs = highlight_sprites(np.pad(np.ones((5, 5), bool), ((1, 10), (2, 40))))
    assert hs["sprites"] == 4 and hs["sprite_tiles"] == 25, hs
    assert hs["line_max"] == 2 and hs["line_px_max"] == 40 and hs["fits"], hs
    pal_h = np.array([[0, 0, 0]] + [[116, 116, 116]] * 15, np.uint8)
    ih = np.ones((8, 16), np.uint8)
    pic_h = np.full((8, 16, 3), 172, np.uint8)       # highlight of 116 is 172
    painted_h = np.full((8, 16, 3), 116, np.uint8)
    painted_h[:, 8:] = 58                              # right tile is in shadow
    smh = np.array([[False, True]])
    _, _, nwin, _, img_h, winh = vdp_effects(pic_h, ih, np.zeros((1, 2), np.uint8),
                                             [pal_h], painted_h, "highlight", smh)
    assert winh[0, 0] and tuple(img_h[0, 0]) == (172, 172, 172), img_h[0, 0]
    assert tuple(img_h[0, 8]) == (116, 116, 116), "highlight over shadow must cancel"
    rb2 = build(pic, pp1, dict(rs, mode="both"))
    rb3 = build(pic, pp1, dict(rs, mode="shadow"))
    assert abs(rb2["de_mean"] - rb3["de_mean"]) < 1e-9, "both dE includes highlight"
    ok += 1
    print(f"ok {ok}: highlight cancels over shadow, sprites counted, "
          "exported dE without highlight")

    # a border that is part of the art (a gradient sky) is not a backdrop;
    # a uniform border is
    yy, xx = np.mgrid[0:64, 0:96]
    sky = np.stack([40 + yy, 60 + yy // 2, 100 + xx // 3], 2).astype(np.uint8)
    kk = border_key(sky)
    assert not backdrop_is_real(sky, kk)[0], "gradient border taken as backdrop"
    framed = sky.copy()
    framed[:4], framed[-4:], framed[:, :4], framed[:, -4:] = 0, 0, 0, 0
    assert backdrop_is_real(framed, border_key(framed))[0], "uniform border not a backdrop"
    assert not backdrop_mask(sky, {"key_src": kk, "key": kk, "key_holes": False}).any()

    # shadow on a smooth gradient: no tile-by-tile mosaic, and a hole on a
    # shadow tile counts as the darkened backdrop it shows
    grad = np.stack([60 + yy * 2, 70 + yy * 2, 120 + yy], 2).astype(np.uint8)
    rg = dict(palettes=1, palette_file=None, transparency=True, dithering="none",
              dither_strength="full", cap_scope="image", key=[0, 0, 0],
              key_src=[0, 0, 0], key_holes=False, mode="shadow")
    pg, _, _ = optimize_palettes(grad, rg, 0, rounds=2)
    smg = build(grad, pg, rg)["shadow_mask"]
    flips = int((smg[:, 1:] != smg[:, :-1]).sum())
    assert flips <= smg.shape[0], f"shadow mosaic on a smooth gradient: {flips} flips"
    holes = np.zeros((16, 16, 3), np.uint8)
    holes[:, :, 2] = 116
    holes[::2, ::2] = (116, 116, 116)    # a quarter of each tile is backdrop
    rh = dict(rg, key_holes=True, mode="shadow", key=[116, 116, 116],
              key_src=[116, 116, 116])
    blk = palette_options(holes, [np.array([[116, 116, 116]] + [[0, 0, 116]] * 15,
                                           np.uint8)], rh)
    assert blk[1][1][0, 0] > 0, "a hole on a shadow tile must cost the darkened backdrop"
    ok += 1
    print(f"ok {ok}: fake backdrop detected, no shadow mosaic ({flips} flips), "
          "holes counted on shadow tiles")

    # 21. a flat dark pit ringed by bright rock: the forced-normal border used
    # to show a dotted halo; now the pit goes normal on one solid colour
    rng = np.random.default_rng(3)
    pit = np.clip(np.array([0, 200, 235]) + rng.normal(0, 25, (128, 128, 3)),
                  0, 255).astype(np.uint8)
    pit[:, :, 0] = 0
    yy, xx = np.indices((128, 128))
    inside = (np.abs(yy - 64) < 36) & (np.abs(xx - 64) < 36)   # off the tile grid
    pit[inside] = (0, 70, 0)       # = shadow of (0, 116, 0), off the normal grid
    pp = [np.array([[0, 0, 0], [0, 52, 0], [0, 87, 0], [0, 116, 0], [0, 144, 172],
                    [0, 172, 206], [0, 206, 255], [0, 172, 172], [0, 206, 206],
                    [0, 144, 206], [0, 255, 255], [0, 116, 144], [0, 172, 255],
                    [0, 206, 172], [0, 144, 144], [0, 87, 116]], np.uint8)]
    rp = dict(palettes=1, palette_file=None, transparency=True, dithering="floyd",
              dither_strength="balanced", cap_scope="image", key=None,
              key_holes=False, mode="shadow")
    _, tp_off, _ = assign_palettes(pit, pp, dict(rp, shadow_clean=False))
    idx_on, tp_on, _ = assign_palettes(pit, pp, rp)
    core = np.zeros((16, 16), bool)
    core[5:11, 5:11] = True
    assert tp_off[core].min() >= 1, "without the cleaning the pit should use shadow"
    assert tp_on[core].max() == 0, "the cleaned pit must be normal"
    core_px = np.repeat(np.repeat(core, 8, 0), 8, 1)
    assert len(np.unique(idx_on[core_px])) == 1, "the cleaned pit must be one solid colour"
    ok += 1
    print(f"ok {ok}: flat dark pit ringed by bright detail goes normal on one solid "
          "colour (shadow kept with shadow_clean off)")

    # 22. a flat dark shape (a door) split between normal and shadow tiles:
    # keep_contours puts every tile it touches in shadow; a bright one takes
    # the cheaper state
    rng = np.random.default_rng(5)
    img = np.clip(rng.normal(60, 22, (64, 64, 3)), 0, 120).astype(np.uint8)   # dark wall
    img[12:44, 12:44] = (0, 36, 23)                 # off the tile grid
    blk = np.stack([np.full((8, 8), 1.0), np.full((8, 8), 4.0)])   # normal cheaper
    tp_in = np.zeros((8, 8), np.uint8)
    tp_in[1, 1:6] = 1                    # the rim in shadow, the middle normal
    out = keep_contours(img, blk, 1, tp_in)
    door = np.zeros((8, 8), bool)
    door[1:6, 1:6] = True
    assert out[door].min() == 1, "every tile of the dark door must go shadow"
    assert out[~door].max() == 0, "tiles outside the door must not change"
    img2 = img.copy()
    img2[12:44, 12:44] = (220, 220, 220)
    out2 = keep_contours(img2, blk, 1, tp_in)
    assert out2[door].max() == 0, "a bright flat shape takes the cheaper state (normal)"
    ok += 1
    print(f"ok {ok}: a flat shape with an outline is never split between normal and "
          "shadow (dark goes shadow, bright takes the cheaper state)")

    # 23. v2.12 resize: one side keeps the aspect ratio, two sides do not;
    # nearest adds no colour, an interpolation may
    assert resize_text("width") == "320x" and resize_text("height") == "x224"
    assert resize_text("none") == "none" and resize_text("0x0") == "none"
    assert resize_text("400 X 300") == "400x300" and resize_text("x300") == "x300"
    assert resize_size(640, 448, "320x") == (320, 224)
    assert resize_size(640, 448, "x112") == (160, 112)
    assert resize_size(640, 448, "100x100") == (100, 100)
    for bad in ("abc", "4x", "x99999"):
        try:
            parse_resize(bad)
        except SystemExit:
            continue
        raise AssertionError(f"resize {bad} should be refused")
    stripes = np.zeros((16, 16, 3), np.uint8)
    stripes[:, ::2] = 255
    n0 = len(np.unique(resize_to(stripes, "24x", "nearest").reshape(-1, 3), axis=0))
    n1 = len(np.unique(resize_to(stripes, "24x", "bilinear").reshape(-1, 3), axis=0))
    assert resize_to(stripes, "24x").shape == (24, 24, 3)
    assert n0 == 2 and n1 > 2, (n0, n1)
    ok += 1
    print(f"ok {ok}: resize keeps the aspect ratio with one side, nearest adds no colour")

    # 24. v2.12 tile cut: a clean tile used many times is never replaced by a
    # rare dotted one (the per use cost alone did it, and the dotted tile,
    # repeated everywhere, drew a grid of black dots on a flat grey)
    # 6 flat columns on the left; 1 to 3 black dots on every tile on the
    # right. The dotted tiles merge among themselves first (they are close in
    # the picture), then the group meets the flat tile: v2.11 dirtied all 48.
    rng = np.random.default_rng(0)
    nh, nw, split = 8, 16, 6
    tiles = np.full((nh, nw, 8, 8), 2, np.uint8)
    for ty in range(nh):
        for tx in range(split, nw):
            for _ in range(rng.integers(1, 4)):
                tiles[ty, tx, rng.integers(8), rng.integers(8)] = 1
    idx = tiles.transpose(0, 2, 1, 3).reshape(nh * 8, nw * 8)
    pal = np.zeros((16, 3), np.uint8)
    pal[2] = (52, 52, 52)
    out, _ = reduce_tiles_windows(idx, [pal], np.zeros((nh, nw), np.int32), 6, 0)
    got = out.reshape(nh, 8, nw, 8).transpose(0, 2, 1, 3)
    assert (got[:, :split] == 2).all(), "a clean tile used many times went dotted"
    assert len(dedup(to_tiles(out))[0]) <= 6
    ok += 1
    print(f"ok {ok}: the tile cut keeps a clean tile used many times (no dotted grid)")

    # 25. v2.13 palette file for the sweep: 16 colours per palette, colour 0
    # is the backdrop slot; a short file has only colours; 5 palettes refused
    import tempfile
    cols = MD_GRID_RGB[np.linspace(0, len(MD_GRID_RGB) - 1, 32).astype(int)].astype(np.uint8)
    with tempfile.TemporaryDirectory() as td:
        p32 = os.path.join(td, "a.pal")
        with open(p32, "w") as f:
            f.write("JASC-PAL\n0100\n32\n" + "\n".join(" ".join(str(v) for v in c)
                                                      for c in cols))
        p5 = os.path.join(td, "b.pal")
        with open(p5, "w") as f:
            f.write("\n".join(" ".join(str(v) for v in c) for c in cols[:5]))
        key = (0, 0, 255)
        ps, _ = load_palette_set(p32, key)
        assert len(ps) == 2 and all(p.shape == (16, 3) for p in ps)
        assert (ps[0][0] == key).all() and (ps[1][1:] == cols[17:]).all()
        ps, _ = load_palette_set(p5, key)
        assert (ps[0][1:6] == cols[:5]).all() and (ps[0][6:] == cols[4]).all()
        assert len(load_palette_set(f"{p32};{p5}", key)[0]) == 3
        try:
            load_palette_set(f"{p32};{p32};{p5}", key)
            raise AssertionError("5 palettes accepted")
        except SystemExit:
            pass
    ok += 1
    print(f"ok {ok}: palette files give 16-colour palettes with the backdrop at 0")

    # 26. v2.13 colour weight: at 100% a grey ramp never takes a near-grey;
    # lower, it does, and the tint the eye sees after the mix stays small
    ramp = np.repeat(np.linspace(40, 200, 96)[None, :], 32, 0)
    ramp = np.repeat(ramp[..., None], 3, 2).astype(np.uint8)
    pal_t = np.array([(v, v, v) for v in (52, 87, 116, 144, 172, 206)]
                     + [(144, 172, 172), (172, 144, 144), (87, 116, 116), (116, 87, 87)],
                     np.float64)
    tinted = lambda i: int((i >= 6).sum())   # noqa: E731

    def lab_pair():
        return rgb_to_lab(ramp.reshape(-1, 3).astype(np.float64)), rgb_to_lab(pal_t)

    try:
        set_color_weight(1.0)
        n1 = tinted(floyd(*lab_pair(), ramp.shape[:2]))
        set_color_weight(0.3)
        i3 = floyd(*lab_pair(), ramp.shape[:2])
    finally:
        set_color_weight(1.0)
    shown = true_lab(pal_t[i3].reshape(-1, 3)).reshape(32, 96, 3)
    left = np.hypot(*np.moveaxis(_box3(shown)[..., 1:], -1, 0))
    assert n1 == 0 and tinted(i3) > 0, (n1, tinted(i3))
    assert float(left.mean()) < 3.0, float(left.mean())
    for bad in (-0.1, 1.5):
        try:
            set_color_weight(bad)
            raise AssertionError(f"colour weight {bad} accepted")
        except SystemExit:
            pass
    set_color_weight(1.0)
    ok += 1
    print(f"ok {ok}: colour weight lets near-greys in only below 100%")

    # 27. v2.14 colour weight 0 and grey mode, on a flat dark grey with a
    # ladder of 4 palettes by grey (saturated darks, as in a real ladder): the
    # floor stays dark. v2.13 at 0% chose the tiles by plain Lab and turned it
    # into a light green.
    flat = np.full((32, 64, 3), 30, np.uint8)
    flat[:, 32:] = 90
    lad = [np.array([(0, 0, 0)] + [tuple(int(v) for v in c) for c in p]
                    + [tuple(int(v) for v in p[-1])] * (15 - len(p)), np.uint8)
           for p in ([(0, 0, 52), (0, 0, 87), (52, 0, 0), (52, 0, 52), (52, 52, 52),
                      (0, 52, 0), (52, 0, 87), (87, 0, 52)],
                     [(87, 87, 87), (0, 87, 87), (87, 52, 87), (116, 87, 87),
                      (87, 116, 87), (116, 116, 116), (0, 144, 52), (116, 87, 144)])]
    try:
        for cw, gm in ((0.0, False), (1.0, True)):
            set_color_weight(cw)
            set_grey_mode(gm)
            r = dict(palettes=2, palette_file=None, transparency=False, dithering="floyd",
                     dither_strength="balanced", cap_scope="image", key=None,
                     key_holes=False, mode="normal")
            idx, tp, _ = assign_palettes(flat, lad, r)
            rows = np.repeat(np.repeat(tp, 8, 0), 8, 1)
            out = np.asarray(lad, np.uint8)[rows, idx]
            g = grey_value(out) if gm else true_lab(out.reshape(-1, 3).astype(
                np.float64))[:, 0].reshape(out.shape[:2]) * 2.55
            want = grey_value(flat) if gm else true_lab(flat.reshape(-1, 3).astype(
                np.float64))[:, 0].reshape(flat.shape[:2]) * 2.55
            err = float(np.abs(_box3(g[..., None])[..., 0] - _box3(want[..., None])[..., 0]).mean())
            assert err < 6.0, (cw, gm, err)
        assert abs(float(grey_value(np.array([52, 52, 52]))) - 49) < 1e-9
        assert abs(float(grey_value(np.array([50, 50, 50]))) - 50) < 1e-9
        for bad in ("maybe",):
            try:
                set_grey_mode(bad)
                raise AssertionError("bad grey mode accepted")
            except SystemExit:
                pass
    finally:
        set_color_weight(1.0)
        set_grey_mode(False)
    ok += 1
    print(f"ok {ok}: colour weight 0 and grey mode keep the lightness")

    # 28. v2.14 scroll margin: the per-view windows grow one tile on each axis
    # that is longer than the view, and only there
    try:
        for vh in (224, 240):
            set_view_height(vh)
            for margin in (False, True):
                set_scroll_margin(margin)
                m = 1 if margin else 0
                ws = list(windows_of(60, 80))
                assert {(x1 - x0, y1 - y0) for x0, x1, y0, y1 in ws} == {(40 + m, vh // 8 + m)}
                assert len(ws) == (60 - vh // 8 - m + 1) * (80 - 40 - m + 1)
                ws = list(windows_of(100, 40))          # a 320 px wide image
                assert {(x1 - x0, y1 - y0) for x0, x1, y0, y1 in ws} == {(40, vh // 8 + m)}
                ws = list(windows_of(vh // 8, 40))      # exactly one screen
                assert len(ws) == 1
        assert "scroll margin" in view_label()
        try:
            set_scroll_margin("maybe")
            raise AssertionError("bad scroll margin accepted")
        except SystemExit:
            pass
    finally:
        set_scroll_margin(False)
        set_view_height(224)
    ok += 1
    print(f"ok {ok}: scroll margin counts one more tile row and column per view")

    # 29. ordered2: the 2x2 Bayer at 50% gives exactly 2N-1 tones on a ramp,
    # only between neighbours in lightness, always as a checkerboard
    greys = np.array([[v, v, v] for v in LEVELS], np.uint8)          # N = 8
    # 64 flat steps 4 px wide, so every 2x2 cell has one target
    ramp = np.repeat(np.repeat(np.linspace(0, 255, 64), 4)[None, :], 16, 0)
    ramp = np.repeat(ramp[..., None], 3, 2)
    lab_r = rgb_to_lab(ramp.reshape(-1, 3))
    i2, e2 = _paint_lab_err(lab_r, rgb_to_lab(greys.astype(np.float64)), ramp.shape[:2],
                            "ordered2", "full")
    tones = set()
    for x in range(0, 256, 2):
        cell = i2[0:2, x:x + 2]
        a, b = int(cell[0, 0]), int(cell[0, 1])
        a, b = min(a, b), max(a, b)
        assert b - a <= 1, ("only neighbours mix", x, a, b)
        assert cell[0, 0] == cell[1, 1] and cell[0, 1] == cell[1, 0]
        tones.add((a, b))
    assert len(tones) == 2 * len(greys) - 1, sorted(tones)
    assert np.isfinite(e2).all()
    # strength "clean" asks for a bigger gain, so it never checkers more
    i3, _ = _paint_lab_err(lab_r, rgb_to_lab(greys.astype(np.float64)), ramp.shape[:2],
                           "ordered2", "clean")
    mixed = lambda ii: int((ii[:, 1:] != ii[:, :-1]).sum())
    assert mixed(i3) <= mixed(i2)
    ok += 1
    print(f"ok {ok}: ordered2 gives {len(tones)} tones from {len(greys)} greys (2N-1)")

    # 30. v2.15 grain cost of the ordered dithers: the dark purple road of
    # a city background with a palette of dark navy, light tan and a blue grey. Without
    # the cost, "full" drew the road as navy with tan dots (the yellow drizzle)
    global GRAIN_COST, ORDERED_NEIGHBOURS
    road = np.full((32, 32, 3), (52, 38, 65), np.float64)
    pal_r = np.array([[0, 0, 52], [206, 172, 116], [52, 52, 87]], np.float64)
    lab_road, lab_pr = rgb_to_lab(road.reshape(-1, 3)), rgb_to_lab(pal_r)
    keep_cost, keep_nb = GRAIN_COST, ORDERED_NEIGHBOURS
    try:
        tan = {}
        for cost in (0.0, keep_cost):
            GRAIN_COST = cost
            ORDERED_NEIGHBOURS = cost > 0      # the v2.14 behaviour had all pairs
            for mode in ("ordered4", "ordered8", "halftone", "bluenoise"):
                i_r, _ = _paint_lab_err(lab_road, lab_pr, (32, 32), mode, "full")
                tan[(cost, mode)] = float((i_r == 1).mean())
    finally:
        GRAIN_COST, ORDERED_NEIGHBOURS = keep_cost, keep_nb
    for mode in ("ordered4", "ordered8", "halftone", "bluenoise"):
        assert tan[(0.0, mode)] > 0.05, ("the old drizzle", mode, tan)
        assert tan[(keep_cost, mode)] == 0.0, ("no tan dots on the road", mode, tan)
    ok += 1
    print(f"ok {ok}: ordered dithers pay for their grain (tan dots on the road: "
          f"{100 * tan[(0.0, 'ordered4')]:.0f}% before, 0% now)")

    # 31. v2.16 neighbour pairs: a neutral grey with black, a warm grey and
    # white. Black and white mix exactly to it, but the warm grey sits between
    # them, so the pair is black dots in white (salt and pepper). Only
    # neighbours may pair now: no black pixel on the flat grey.
    flat = np.full((32, 32, 3), 150.0)
    pal_n = np.array([[0, 0, 0], [116, 116, 87], [255, 255, 255]], np.float64)
    lab_f, lab_pn = rgb_to_lab(flat.reshape(-1, 3)), rgb_to_lab(pal_n)
    keep_cost, keep_nb = GRAIN_COST, ORDERED_NEIGHBOURS
    try:
        black = {}
        GRAIN_COST = 0.0                   # the pair choice alone
        for nb in (False, True):
            ORDERED_NEIGHBOURS = nb
            for mode in ("ordered4", "ordered8", "halftone", "bluenoise"):
                i_n, _ = _paint_lab_err(lab_f, lab_pn, (32, 32), mode, "full")
                black[(nb, mode)] = float((i_n == 0).mean())
    finally:
        GRAIN_COST, ORDERED_NEIGHBOURS = keep_cost, keep_nb
    for mode in ("ordered4", "ordered8", "halftone", "bluenoise"):
        assert black[(False, mode)] > 0.05, ("all pairs: black dots", mode, black)
        assert black[(True, mode)] == 0.0, ("neighbours: no black", mode, black)
    # ... and the smooth target: a flat area with a faint brush texture keeps
    # one mix ratio, so the pattern repeats instead of drifting
    rng = np.random.default_rng(1)
    brush = np.clip(flat + rng.normal(0, 1.5, flat.shape), 0, 255)
    lab_b = rgb_to_lab(brush.reshape(-1, 3))
    i_b, _ = _paint_lab_err(lab_b, lab_pn, (32, 32), "ordered4", "full")
    i_f, _ = _paint_lab_err(lab_f, lab_pn, (32, 32), "ordered4", "full")
    drift = float((i_b != i_f).mean())
    assert drift < 0.05, ("brush texture moved the pattern", drift)
    ok += 1
    print(f"ok {ok}: ordered dithers mix neighbours only (black dots: "
          f"{100 * black[(False, 'ordered4')]:.0f}% before, 0% now; "
          f"pattern drift on a brushed flat area {100 * drift:.0f}%)")

    # 32. v2.16 solid preference: a soft grey ramp with three greys. Higher
    # preference = fewer pixels off their nearest solid colour, for the
    # ordered dithers, ordered2 and the diffusions; 0.5 = the presets as they are
    ramp_g = np.repeat(np.linspace(60, 200, 64)[None, :, None], 32, 0).repeat(3, 2)
    lab_g = rgb_to_lab(ramp_g.reshape(-1, 3))
    pal_g = rgb_to_lab(np.array([[52, 52, 52], [116, 116, 116], [206, 206, 206]],
                                np.float64))
    near = dists(lab_g, pal_g).argmin(1).reshape(32, 64)
    dots = {}
    try:
        for sp in (0.0, 0.5, 1.0):
            set_solid_pref(sp)
            for mode in ("ordered4", "ordered2", "bluenoise", "floyd"):
                i_g, _ = _paint_lab_err(lab_g, pal_g, (32, 64), mode, "balanced")
                dots[(sp, mode)] = float((i_g != near).mean())
    finally:
        set_solid_pref(0.5)
    for mode in ("ordered4", "ordered2", "bluenoise", "floyd"):
        assert dots[(0.0, mode)] >= dots[(0.5, mode)] >= dots[(1.0, mode)], (mode, dots)
        assert dots[(0.0, mode)] > dots[(1.0, mode)], ("the preference does something",
                                                       mode, dots)
    for bad in (-0.1, 1.5):
        try:
            set_solid_pref(bad)
            raise AssertionError(("accepted", bad))
        except SystemExit:
            pass
    set_solid_pref(0.5)
    ok += 1
    print(f"ok {ok}: solid preference trades dots for solid colour (ordered4 dots "
          f"{100 * dots[(0.0, 'ordered4')]:.0f}% / {100 * dots[(0.5, 'ordered4')]:.0f}% / "
          f"{100 * dots[(1.0, 'ordered4')]:.0f}%, floyd "
          f"{100 * dots[(0.0, 'floyd')]:.0f}% / {100 * dots[(0.5, 'floyd')]:.0f}% / "
          f"{100 * dots[(1.0, 'floyd')]:.0f}% at 0, 50, 100%)")

    # 33. v2.17 normal/shadow uniformity. One source colour in 2 normal tiles
    # (shown 52,52,52) and 6 shadow tiles (shown 29,29,29): its home is shadow,
    # the target pulls every pixel toward 29 by u, every tile pays
    # for being normal, and the jump drops to 0 once both sides show the same.
    src = np.full((8, 64, 3), 40, np.uint8)
    shp = np.zeros((8, 64), bool)
    shp[:, 16:] = True
    shown = np.where(shp[..., None], 29, 52).astype(np.uint8)
    shown = np.broadcast_to(shown, (8, 64, 3)).copy()
    for u in (0.5, 1.0):
        tgt, (pen_s, pen_n) = uniform_plan(src, shown, shp, u)
        assert np.allclose(tgt, (1 - u) * 40 + u * 29), tgt[0, 0]
        assert np.allclose(pen_s, 0.0)
        assert np.allclose(pen_n, UNIFORM_HOME_W * u)     # any tile pays to be normal
    assert uniform_plan(src, shown, shp, 0.0) is None
    j, share = normal_shadow_jump(src, shown, shp)
    assert j > 5 and abs(share - 0.25) < 1e-9, (j, share)
    same = np.full((8, 64, 3), 29, np.uint8)
    assert normal_shadow_jump(src, same, shp)[0] < 1e-9
    assert normal_shadow_jump(src, shown, np.zeros_like(shp)) is None
    assert uniform_of({"mode": "normal", "uniform": 1.0}) == 0.0
    assert uniform_of({"mode": "shadow", "uniform": 0.4}) == 0.4
    for bad in (-0.1, 1.5):
        try:
            set_uniform(bad)
            raise AssertionError(("accepted", bad))
        except SystemExit:
            pass
    set_uniform(0.0)
    ok += 1
    print(f"ok {ok}: normal/shadow uniformity pulls a shared colour to its home "
          f"state (jump {j:.1f} dE on 25% -> 0 when both sides match)")

    # 34. a strip whose bottom is all transparent (backdrop): the band seed of
    # the empty bands had no pixel and k-means divided by zero. Now an empty
    # band takes the art of the whole picture, and a picture of backdrop only
    # gets palettes of the backdrop colour.
    strip = np.full((64, 16, 3), 255, np.uint8)
    yy2, xx2 = np.mgrid[0:24, 0:16]
    strip[:24] = np.stack([40 + 6 * yy2, 60 + 4 * xx2, 90 + 3 * yy2], 2).astype(np.uint8)
    rs = dict(palettes=4, palette_file=None, transparency=True, dithering="none",
              dither_strength="full", cap_scope="image", key=[255, 255, 255],
              key_src=[255, 255, 255], key_holes=True, mode="normal")
    for mode in ("normal", "shadow"):
        ps, _, _ = optimize_palettes(strip, dict(rs, mode=mode), 0, rounds=2)
        bs = build(strip, ps, dict(rs, mode=mode))
        assert len(ps) == 4 and bs["de_mean"] < 10, (mode, bs["de_mean"])
    blank = np.full((32, 16, 3), 255, np.uint8)
    pb = palettes_per_band(blank, rs, bands_of(32, 4))
    assert all((np.asarray(p) == 255).all() for p in pb), pb
    ok += 1
    print(f"ok {ok}: a strip with an all-transparent bottom converts (dE "
          f"{bs['de_mean']:.2f}); backdrop only gives backdrop palettes")

    # 35. v2.18 regions: nothing marked changes nothing; a region painted
    # without dither gets the plain nearest colour; the shadow rules hold;
    # the file keeps the marks.
    yy3, xx3 = np.mgrid[0:32, 0:32]
    img3 = np.stack([30 + 6 * yy3, 40 + 5 * xx3, 120 + 3 * yy3], 2).clip(0, 255).astype(np.uint8)
    rr3 = dict(palettes=2, palette_file=None, transparency=True, dithering="floyd",
               dither_strength="balanced", cap_scope="image", key=None, mode="normal")
    ps3, _, _ = optimize_palettes(img3, rr3, 0, rounds=1)
    o1 = palette_options(img3, ps3, rr3)
    zero = region_resp(np.zeros((32, 32), np.uint8), [{"name": "a", "dithering": "none"}])
    o2 = palette_options(img3, ps3, dict(rr3, regions=zero))
    assert all((x[0] == y[0]).all() and np.array_equal(x[1], y[1]) and np.array_equal(x[2], y[2])
               for x, y in zip(o1, o2)), "unmarked regions changed the result"
    m3 = np.zeros((32, 32), np.uint8)
    m3[:16] = 1
    reg3 = region_resp(m3, [{"name": "sky", "dithering": "none"}])
    o3 = palette_options(img3, ps3, dict(rr3, regions=reg3))
    on = palette_options(img3, ps3, dict(rr3, dithering="none"))
    assert all((x[0][:16] == y[0][:16]).all() for x, y in zip(o3, on)), "region not plain"
    assert any((x[0][16:] != y[0][16:]).any() for x, y in zip(o3, on)), "rest lost its dither"
    assert uses_dither(dict(rr3, dithering="none", regions=region_resp(
        m3, [{"name": "g", "dithering": "floyd"}])))
    dark3 = (img3 // 3).astype(np.uint8)
    m4 = np.zeros((32, 32), np.uint8)
    m4[:, :16] = 1
    m4[:, 16:] = 2
    reg4 = region_resp(m4, [{"name": "a", "shadow": "always"}, {"name": "b", "shadow": "never"}])
    rs4 = dict(rr3, mode="shadow", dithering="none", regions=reg4)
    ps4, _, _ = optimize_palettes(dark3, rs4, 0, rounds=1)
    b4 = build(dark3, ps4, rs4)
    sm4 = b4["shadow_mask"]
    assert sm4 is not None and sm4[:, :2].all() and not sm4[:, 2:].any(), sm4
    mt = np.zeros((16, 16), np.uint8)
    mt[:5, :8] = 2          # 40 of the 64 pixels of the first tile
    mt[8:, 8:] = 1
    assert region_tiles(mt).tolist() == [[2, 0], [0, 1]], region_tiles(mt)
    assert mask_resize(mt, (32, 32))[8, 4] == 2 and mask_pad(mt, (24, 16)).shape == (24, 16)
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        pth = os.path.join(td, "x.regions.json")
        save_regions(pth, mt, [{"name": "a"}, {"name": "b", "dithering": "ordered4",
                                               "solid": 0.8, "shadow": "never"}])
        back = load_regions(pth)
        assert np.array_equal(back["mask"], mt) and back["recipes"][1]["solid"] == 0.8
    try:
        region_recipe({"name": "x", "dithering": "zigzag"})
        raise AssertionError("bad dither accepted")
    except SystemExit:
        pass
    ok += 1
    print(f"ok {ok}: regions - unmarked = no change, a plain region is plain, "
          f"never/always shadow hold, the file keeps the marks")

    # 36. v2.19 second plane: off = no change; a tile with the colours of two
    # palettes is drawn whole; the layers show what the picture says; the cap
    # holds for both planes; shadow is shared by the two tiles of a cell.
    rng6 = np.random.default_rng(5)
    reds = np.array([[36 * i, 0, 0] for i in range(1, 8)], float)
    blues = np.array([[0, 36 * i, 255] for i in range(0, 8)], float)
    cols6 = snap_md(np.vstack([reds, blues]).reshape(1, -1, 3))[0]
    greens = snap_md(np.array([[255, 36 * i, 36 * j] for i in range(0, 8)
                               for j in (0, 4)], float).reshape(1, -1, 3))[0][:15]
    pa, pb = np.unique(cols6, axis=0)[:15], np.unique(greens, axis=0)[:15]
    art6 = np.zeros((64, 64, 3), np.uint8)
    pick_a = pa[rng6.integers(len(pa), size=(64, 64))]
    pick_b = pb[rng6.integers(len(pb), size=(64, 64))]
    art6[:] = pick_a
    art6[:, 32:] = pick_b[:, 32:]
    art6[24:40] = np.where(rng6.random((16, 64, 1)) < 0.5, pick_a[24:40], pick_b[24:40])
    r6 = dict(palettes=2, palette_file=None, transparency=True, dithering="none",
              dither_strength="balanced", cap_scope="image", key=None, mode="normal")
    key6 = np.zeros((1, 3), np.uint8)
    fix6 = [np.vstack([key6, np.resize(p, (15, 3))]).astype(np.uint8) for p in (pa, pb)]
    assert second_build(art6, fix6, r6) is None and second_prices(r6, art6, 2) is None
    assert second_prices(dict(r6, second=0.5), art6, 1) is None
    b6 = second_build(art6, fix6, dict(r6, second=0.5))
    eff6 = np.asarray(fix6, np.uint8)
    assert (eff6[b6["rows_both"], b6["idx_both"]] == art6).all(), "two palettes not exact"
    assert b6["front_cells"] == 16, b6["front_cells"]
    low6 = np.where(b6["front"] > 0, b6["front"], b6["idx"])
    assert (low6 == b6["idx_both"]).all() and (b6["idx"] > 0).all()
    for cap6 in (70, 60, 40):
        c6 = second_build(art6, fix6, dict(r6, second=0.5), vq=cap6)
        if c6 is not None:
            assert two_plane_peak(c6["idx"], c6["front"], "image")[0] <= cap6
    assert tile_room(320, 224) == 1520 and tile_room(512, 512) == 1328
    room = globals()["tile_room"]
    globals()["tile_room"] = lambda w, h: 70       # automatic: no more than fits
    try:
        a6 = second_build(art6, fix6, dict(r6, second=0.5, cap_auto=True), vq=64)
    finally:
        globals()["tile_room"] = room
    assert a6 and two_plane_peak(a6["idx"], a6["front"], "image")[0] <= 70
    reg6 = np.zeros((64, 64), np.uint8)
    reg6[:, :32] = 1
    s6 = second_build(art6, fix6, dict(r6, regions=region_resp(
        reg6, [{"name": "left", "second": 0.5}])))
    assert s6["front_cells"] == 8 and not (s6["front"][:, 32:] > 0).any()
    dark6 = (art6 // 2).astype(np.uint8)
    rs6 = dict(r6, mode="shadow", second=1.0)
    p6, _, _ = optimize_palettes(dark6, rs6, 0, rounds=1)
    d6 = second_build(dark6, p6, rs6)
    if d6 is not None:
        on6 = d6["front"] > 0
        assert ((d6["rows_both"][on6] >= 2)
                == np.repeat(np.repeat(d6["tile_pal_eff"], 8, 0), 8, 1)[on6].__ge__(2)).all()
    ok += 1
    print(f"ok {ok}: second plane - off changes nothing, a tile of two palettes is exact, "
          "the cap counts both planes, a region may use it alone")

    # 37. v2.19 fine palette search: off = the same palettes; on = never a
    # worse picture by what it is judged by, with dots and without, and the
    # same seed gives the same palettes; the backdrop stays out of the search.
    rng7 = np.random.default_rng(11)
    art7 = np.zeros((64, 64, 3), np.uint8)
    for ty in range(8):
        for tx in range(8):
            two7 = rng7.integers(0, 256, (2, 3))
            mix7 = rng7.random((8, 8, 1))
            art7[ty * 8:ty * 8 + 8, tx * 8:tx * 8 + 8] = two7[0] * mix7 + two7[1] * (1 - mix7)
    for dith, mode in (("none", "normal"), ("ordered4", "normal"), ("none", "shadow")):
        r7 = dict(palettes=2, palette_file=None, transparency=True, dithering=dith,
                  dither_strength="balanced", cap_scope="image", key=None, mode=mode)
        u7 = optimize_palettes(art7, r7, 0, rounds=1)
        o7 = optimize_palettes(art7, dict(r7, fine=False), 0, rounds=1)
        assert all(np.array_equal(a, b) for a, b in zip(u7[0], o7[0]))
        f7 = optimize_palettes(art7, dict(r7, fine=True), 0, rounds=1)
        g7 = optimize_palettes(art7, dict(r7, fine=True), 0, rounds=1)
        assert all(np.array_equal(a, b) for a, b in zip(f7[0], g7[0])), "fine not stable"

        def seen7(res):
            if dith == "none":
                return assign_palettes(art7, res[0], r7)[2]
            rows = np.repeat(np.repeat(np.asarray(res[2]), 8, 0), 8, 1)
            return percebido(art7, np.asarray(eff_pals(res[0], r7), np.uint8)[rows, res[1]])
        assert seen7(f7) <= seen7(u7) + 1e-6, (dith, mode, seen7(f7), seen7(u7))
    hole7 = np.zeros((64, 64), bool)
    hole7[:, :4] = True
    art7b = art7.copy()
    art7b[hole7] = (255, 0, 255)
    for around in ("picture", "tile"):
        a7 = more_contrast(art7b, hole7, around, 1.0)
        assert np.abs(a7.astype(int) - art7b).max() <= 1
        art7c = art7b.copy()
        art7c[hole7] = (0, 255, 0)
        assert np.array_equal(more_contrast(art7b, hole7, around, 1.5)[~hole7],
                              more_contrast(art7c, hole7, around, 1.5)[~hole7])
    ok += 1
    print(f"ok {ok}: fine palette search - off changes nothing, on is never worse, "
          f"the same seed gives the same palettes")

    # 38. test build, the new palette search: off = the same palettes; on =
    # never worse by what the gallery shows (mean error, or the error the eye
    # sees with dots), the same seed gives the same palettes, and the order
    # step only reorders (same colours per palette, backdrop at index 0).
    for dith, mode in (("none", "normal"), ("ordered4", "normal"), ("none", "shadow")):
        r8 = dict(palettes=3, palette_file=None, transparency=True, dithering=dith,
                  dither_strength="balanced", cap_scope="image", key=None, mode=mode)
        u8 = optimize_palettes(art7, r8, 0, rounds=1)
        o8 = optimize_palettes(art7, dict(r8, learn=False), 0, rounds=1)
        l8 = optimize_palettes(art7, dict(r8, learn=True), 0, rounds=1)
        m8 = optimize_palettes(art7, dict(r8, learn=True), 0, rounds=1)
        assert all(np.array_equal(a, b) for a, b in zip(l8[0], m8[0])), "new search not stable"
        # v2.21: the new search is the default
        assert all(np.array_equal(a, b) for a, b in zip(u8[0], l8[0])), "default is not the new search"

        def seen8(res):
            shown = np.asarray(eff_pals(res[0], r8), np.uint8)[_up8(np.asarray(res[2])), res[1]]
            if dith == "none":
                return metrics(art7.reshape(-1, 3), shown.reshape(-1, 3))["de_mean"]
            return percebido(art7, shown)
        assert seen8(l8) <= seen8(o8) + 1e-6, (dith, mode, seen8(l8), seen8(o8))
    pal8 = [np.vstack([[[9, 9, 9]], MD_GRID_RGB[np.random.default_rng(s).choice(
        512, 15, replace=False)]]).astype(np.uint8) for s in range(4)]
    ord8 = learn_order(pal8)
    key8 = lambda p: sorted(map(tuple, np.asarray(p).tolist()))   # noqa: E731
    assert sorted(key8(p) for p in ord8) == sorted(key8(p) for p in pal8)
    assert all(tuple(p[0]) == (9, 9, 9) for p in ord8)
    ok += 1
    print(f"ok {ok}: palette search - off changes nothing, on is never "
          f"worse, the same seed gives the same palettes, the order only reorders")

    # 39. test build, the colour measure of the online quantizer: it goes and
    # comes back to Lab exactly, its palettes stay on the MD grid, and a
    # palette search with it runs.
    lab9 = MD_GRID_LAB.copy()
    set_color_space("rgb241")
    try:
        g9 = MD_GRID_RGB.astype(np.uint8)
        assert np.array_equal(lab_to_rgb(rgb_to_lab(g9)), g9)
        d9 = rgb_to_lab(np.array([[10.0, 20.0, 30.0]])) - rgb_to_lab(np.array([[0.0, 0.0, 0.0]]))
        assert abs((d9 ** 2).sum() - RGB241_K ** 2 * (2 * 100 + 4 * 400 + 900)) < 1e-6
        p9 = optimize_palettes(art7, dict(palettes=2, palette_file=None, transparency=True,
                                          dithering="none", dither_strength="balanced",
                                          cap_scope="image", key=None, mode="normal"),
                               0, rounds=1)[0]
        grid9 = {tuple(c) for c in MD_GRID_RGB.astype(int).tolist()}
        assert all(tuple(int(v) for v in c) in grid9 for p in p9 for c in p[1:])
        # set weights: only the ratio counts, 2-4-1 is the old scale exactly,
        # any set goes and comes back exactly, a wrong set is refused
        s241 = RGB_SCALE.copy()
        assert np.array_equal(s241, RGB241_W * RGB241_K)
        assert set_color_space("rgb:4-8-2") == "rgb:4-8-2" and np.allclose(RGB_SCALE, s241)
        assert set_color_space("3/6/1") == "rgb:3-6-1"
        assert np.array_equal(lab_to_rgb(rgb_to_lab(g9)), g9)
        assert abs((RGB_SCALE ** 2).sum() - (s241 ** 2).sum()) < 1e-9
        for bad9 in ("2-4", "2-0-1", "a-b-c", "2-4-1-1"):
            try:
                parse_rgb_weights(bad9)
                raise AssertionError(bad9)
            except SystemExit:
                pass
    finally:
        set_color_space("lab")
    assert np.array_equal(MD_GRID_LAB, lab9) and color_space() == "lab"
    ok += 1
    print(f"ok {ok}: RGB 2-4-1 colour measure - exact round trip, palettes on "
          f"the MD grid, back to Lab afterwards")

    # 40. pattern dithers: on a grey ramp with black and white, the 4-pick ones
    # draw the 25% and 50% tones where they belong, horizontal fills rows,
    # vertical fills columns, an exact palette colour stays solid, the checker
    # of the online measure orders by real lightness, and both measures run.
    g0 = np.repeat(np.linspace(0, 255, 64)[None, :], 16, 0)
    ramp0 = np.stack([g0, g0, g0], -1).astype(np.uint8)
    bw0 = np.array([[0, 0, 0], [255, 255, 255]], np.uint8)
    for space0 in ("lab", "rgb241"):
        set_color_space(space0)
        try:
            lab0, pal0 = rgb_to_lab(ramp0.reshape(-1, 3)), rgb_to_lab(bw0)
            for mode0 in PATTERN_CELLS:
                i0, e0 = _paint_lab_err(lab0, pal0, (16, 64), mode0, "balanced")
                assert i0[:, 0].max() == 0 and i0[:, -1].min() == 1     # pure ends solid
                share0 = i0.mean(0)
                assert np.all(np.diff(share0[::8]) >= -0.26)            # climbs with the ramp
                assert set(i0[:, 26:38].ravel().tolist()) == {0, 1}     # mid grey is mixed
                if mode0.startswith("horizontal"):
                    assert len(set(i0[0::2, 20:44].ravel().tolist())) <= 2
                    assert (i0[1::2] >= i0[0::2]).all()                 # light rows below
                if mode0.startswith("vertical"):
                    assert (i0[:, 1::2] >= i0[:, 0::2]).all()           # light columns right
            # ordered2 with the online measure: darker colour on even x + y
            c0 = _checker_mix(rgb_to_lab(np.full((4, 3), 120, np.uint8)),
                              rgb_to_lab(np.array([[40, 200, 40], [200, 40, 200]], np.uint8)),
                              (2, 2))[0]
            dark0 = int(np.argmin(true_lab(np.array([[40, 200, 40], [200, 40, 200]],
                                                    np.float64))[:, 0]))
            assert c0[0, 0] == dark0 or (c0 == c0[0, 0]).all()
        finally:
            set_color_space("lab")
    ok += 1
    print(f"ok {ok}: pattern dithers - tones in place, rows and columns, solid ends, "
          f"checker ordered by real lightness in both colour measures")

    # 41. dither strength in %: the old names are 25/50/75 exactly, 0% draws
    # no dots, 100% draws more than 75%, wrong values are refused.
    assert parse_strengths("clean, balanced,full,50, 62.5%") == ["25", "50", "75", "62.5"]
    for bad1 in ("-1", "101", "strong", ""):
        try:
            parse_strengths(bad1)
            raise AssertionError(bad1)
        except SystemExit:
            pass
    rgb1 = (np.random.default_rng(41).random((32, 48, 3)) * 255).astype(np.uint8)
    pal1 = MD_GRID_RGB[::37][:15].astype(np.uint8)
    lab1, lp1 = rgb_to_lab(rgb1.reshape(-1, 3)), rgb_to_lab(pal1)
    near1 = _paint_lab_err(lab1, lp1, (32, 48), "none")[0]
    for mode1 in DITHERS[1:]:
        for name1, pct1 in DITHER_PRESETS.items():
            a1 = _paint_lab_err(lab1, lp1, (32, 48), mode1, name1)
            b1 = _paint_lab_err(lab1, lp1, (32, 48), mode1, pct1)
            assert np.array_equal(a1[0], b1[0]) and np.array_equal(a1[1], b1[1])
        assert np.array_equal(_paint_lab_err(lab1, lp1, (32, 48), mode1, 0)[0], near1)
    for mode1 in ("floyd", "diagonal4", "ordered2"):
        d75 = (_paint_lab_err(lab1, lp1, (32, 48), mode1, 75)[0] != near1).mean()
        d100 = (_paint_lab_err(lab1, lp1, (32, 48), mode1, 100)[0] != near1).mean()
        assert d100 >= d75, (mode1, d75, d100)
    ok += 1
    print(f"ok {ok}: dither strength in % - clean/balanced/full are 25/50/75 exactly, "
          f"0% draws no dots, 100% draws more than 75%")

    print(f"\n{ok}/{ok} tests passed")
    return 0


# --------------------------------------------------------------------------
def _interativo():
    """True when a person is looking at a console window (the frozen .exe)."""
    if not getattr(sys, "frozen", False):
        return False
    try:
        return sys.stdin is not None and sys.stdin.isatty()
    except Exception:
        return False


def _pausa(msg="\npress Enter to close..."):
    try:
        input(msg)
    except Exception:
        pass


def _grava_log(exc):
    """Never fail silently: put the traceback in a file next to the tool."""
    quando = time.strftime("%Y%m%d_%H%M%S")
    destino = os.path.join(ROOT, f"md_fundo_erro_{quando}.log")
    try:
        with open(destino, "w", encoding="utf-8") as f:
            f.write("md_fundo - error report\n")
            f.write(f"when:   {quando}\n")
            f.write(f"argv:   {sys.argv}\n")
            f.write(f"cwd:    {os.getcwd()}\n")
            f.write(f"frozen: {getattr(sys, 'frozen', False)}\n")
            f.write(f"python: {sys.version}\n\n")
            if isinstance(exc, BaseException):
                f.write("".join(traceback.format_exception(
                    type(exc), exc, exc.__traceback__)))
            else:
                f.write(str(exc))
        return destino
    except Exception:
        return None


def main():
    ap = argparse.ArgumentParser(description="Mega Drive background: measure, sample, choose, emit.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    m = sub.add_parser("measure", aliases=["medir"], help="rebuild the texture and find the period")
    m.add_argument("--photos", required=True)
    m.add_argument("--grid", required=True)
    m.add_argument("--scale", default="auto")
    m.add_argument("--step", type=int, default=4)
    m.add_argument("--out")
    m.add_argument("--no-pad", action="store_true")
    m.add_argument("--pad-color")
    m.set_defaults(func=cmd_measure)

    for name, fn in (("sample", cmd_sample), ("emit", cmd_emit)):
        p = sub.add_parser(name, aliases=["amostra"] if name == "sample" else ["emitir"])
        p.add_argument("--source")
        p.add_argument("--samples")
        p.add_argument("--out")
        p.add_argument("--name", default="parede")
        p.add_argument("--res")
        p.add_argument("--n")
        p.add_argument("--seed", type=int, default=0)
        p.add_argument("--no-ask", action="store_true")
        p.add_argument("--palettes", type=int, choices=(1, 2, 3, 4))
        p.add_argument("--palette", choices=("own", "file"))
        p.add_argument("--palette-file")
        p.add_argument("--mode", choices=MODES)
        p.add_argument("--shadow-edges", choices=("clean", "dotted"),
                       help="shadow: flat dark areas ringed by bright detail go normal "
                            "on one solid colour (clean, default) or keep the shadow "
                            "and a dotted border (dotted)")
        p.add_argument("--shadow-contours", choices=("on", "off"),
                       help="shadow: a flat shape with a sharp outline (a door) is never "
                            "split between normal and shadow tiles; dark ones go shadow "
                            "(on, default) - contour before colour")
        p.add_argument("--transparency", choices=("yes", "no"),
                       help="deprecated: index 0 is always the backdrop")
        p.add_argument("--backdrop", choices=("border", "color"),
                       help="where the backdrop colour (index 0 of every palette) comes from")
        p.add_argument("--backdrop-color", help="RRGGBB when --backdrop color")
        p.add_argument("--dithering", choices=DITHERS)
        p.add_argument("--dither-strength",
                       help="0 to 100 (%%): 0 = no dots, 50 = medium, 100 = most dots")
        p.add_argument("--gain", default="auto")
        p.add_argument("--brightness", type=float, default=0.0)
        p.add_argument("--no-pad", action="store_true",
                       help="do not pad the image to multiples of 8")
        p.add_argument("--pad-color", help="RRGGBB of the padded border (default FFFFFF)")
        p.add_argument("--scroll", choices=("yes", "no"))
        p.add_argument("--resize", help="width (320 wide), height (224 tall), none,"
                       " 400x (width 400, aspect kept), x300 (height 300, aspect kept)"
                       " or 400x300 (both sides)")
        p.add_argument("--resize-method", choices=RESIZE_METHODS,
                       help="nearest (default, adds no colour) or an interpolation")
        p.add_argument("--color-weight", type=float,
                       help="colour weight vs lightness, 0..1 (default 1 = normal; "
                            "0 = lightness only)")
        p.add_argument("--solid", type=float,
                       help="dots vs solid colour, 0..1 (default 0.5 = normal; "
                            "higher draws fewer dots, lower dithers more)")
        p.add_argument("--uniform", type=float,
                       help="normal/shadow uniformity, 0..1 (default 0 = off): one "
                            "colour on both sides of a shadow border, less fidelity")
        p.add_argument("--grey", choices=("on", "off"),
                       help="grey mode: measure only the grey a monochrome filter "
                            "shows (BlastEm levels, Rec.601)")
        p.add_argument("--bg-color", help="RRGGBB behind the alpha channel (default FFFFFF)")
        p.add_argument("--oversize", choices=("split", "resize", "none"),
                       help="what to do when a side is over the 512 px plane limit")
        p.add_argument("--max-tiles", type=int,
                       help="cap the unique tiles of every sample (0 = no limit)")
        p.add_argument("--view-height", type=int, choices=(224, 240), default=224,
                       help="height of one view for the per-view cap: 224 NTSC, 240 PAL")
        p.add_argument("--scroll-margin", choices=("on", "off"),
                       help="per-view cap counts one more tile row and column, "
                            "the ones a pixel-by-pixel scroll shows")
        p.add_argument("--cap-scope", choices=("image", "view"),
                       help="does the tile cap apply to the whole image"
                            " or to each 320x240 view")
        p.set_defaults(func=fn, cmd=name)

    c = sub.add_parser("choose", aliases=["escolher"])
    c.add_argument("choice", help="1..4 or A..D")
    c.add_argument("--samples", required=True)
    c.set_defaults(func=cmd_choose)

    sub.add_parser("selftest").set_defaults(func=lambda a: selftest())

    try:
        # an image dragged onto the exe arrives as the only argument
        if (getattr(sys, "frozen", False) and len(sys.argv) == 2
                and os.path.isfile(sys.argv[1])):
            a = ap.parse_args(["sample", "--source", sys.argv[1]])
            rc = a.func(a)
            _pausa()
            return rc

        if getattr(sys, "frozen", False) and len(sys.argv) == 1:
            # double click: no arguments to guess from, so ask for the image and
            # run the normal sample flow (the eight questions come right after)
            print("md_fundo - Mega Drive background tool")
            print("")
            print("type the path of the image (drag it into this window),")
            print("or press Enter to see the command line help.")
            print("")
            try:
                caminho = input("image: ").strip().strip('"')
            except EOFError:
                caminho = ""
            if not caminho:
                ap.print_help()
                _pausa()
                return 0
            if not os.path.exists(caminho):
                print(f"not found: {caminho}")
                _pausa()
                return 1
            a = ap.parse_args(["sample", "--source", caminho])
            rc = a.func(a)
            _pausa()
            return rc

        a = ap.parse_args()
        return a.func(a)
    except KeyboardInterrupt:
        raise
    except SystemExit as exc:
        # argparse and the tool's own "raise SystemExit(...)" land here
        if exc.code not in (0, None) and _interativo():
            _pausa()
        raise
    except BaseException as exc:
        log = _grava_log(exc)
        print("\n--- the tool failed ---")
        print("".join(traceback.format_exception(type(exc), exc, exc.__traceback__)))
        if log:
            print(f"log written: {log}")
        else:
            print("could not write the log file (check the folder permissions)")
        if _interativo():
            _pausa()
        return 1


if __name__ == "__main__":
    sys.exit(main())
