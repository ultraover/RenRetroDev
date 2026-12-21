# -*- coding: utf-8 -*-
"""md_fundo sweep, v2: comparison grid on top of md_fundo_v2.

v1 (md_fundo_sweep.py) carried its own 3,500-line copy of the tool, so every
fix had to be made twice and the copy had already drifted (older make_samples
and cmd_sample). This file keeps ONLY the sweep: everything else is imported
from md_fundo_v2.py.

md_fundo_v2.py is looked up, in order: the folder in MD_FUNDO_DIR, this
folder.
"""
import argparse
import contextlib
import csv
import io
import json
import html
import os
import shutil
import subprocess
import sys
import time
import traceback

_HERE = os.path.dirname(os.path.abspath(__file__))
try:  # frozen .exe: md_fundo_v2 is bundled, nothing to look up
    import md_fundo_v2 as _probe  # noqa: F401
    _FOUND = True
except ImportError:
    _FOUND = False
for _d in ([] if _FOUND else (os.environ.get("MD_FUNDO_DIR"), _HERE)):
    if _d and os.path.isfile(os.path.join(_d, "md_fundo_v2.py")):
        sys.path.insert(0, _d)
        break
else:
    if not _FOUND:
        raise SystemExit("md_fundo_v2.py not found: set MD_FUNDO_DIR to its folder")

from md_fundo_v2 import *  # noqa: E402,F401,F403
from md_fundo_v2 import _grava_log, _interativo, _pausa  # noqa: E402


def _csv_list(text, allowed, name):
    """Parse \"a,b,c\" (or a single value) and validate against allowed."""
    vals = [v.strip() for v in str(text).split(",") if v.strip()]
    if not vals:
        raise SystemExit(f"{name}: empty list")
    out = []
    for v in vals:
        if allowed is not None and v not in allowed:
            raise SystemExit(f"{name}: {v!r} is not one of {allowed}")
        if v not in out:
            out.append(v)
    return out


def _parse_budgets(text, auto_max):
    """One or two per-view tile budgets.

    Blank -> [auto_max, 75% of auto_max]. One value -> [value, 75% of auto_max].
    "max" (v2.22, the Basic mode's "fit the screen") -> auto_max alone, still
    automatic. Values below 8 are raised to 8; duplicates are removed.
    """
    vals = []
    only = False
    for part in str(text or "").replace(";", ",").split(","):
        part = part.strip()
        if part.lower() == "max":
            vals.append(None)
            only = True
            continue
        if not part or part.lower() in ("auto", "none", "-"):
            continue
        try:
            v = int(part)
        except ValueError:
            raise SystemExit(f"--max-tiles: {part!r} is not an integer")
        if v > 0:
            vals.append(max(8, v))
    auto_max = max(8, int(auto_max))
    auto_75 = max(8, int(round(auto_max * 0.75)))
    vals = [auto_max if v is None else v for v in vals]
    if not vals:
        vals = [auto_max, auto_75]
    elif len(vals) == 1 and vals[0] != auto_75 and not only:
        vals.append(auto_75)
    out = []
    for v in vals:
        if v not in out:
            out.append(v)
    return out[:2], auto_max, auto_75


def typed_budgets(text):
    """The caps the author typed (the others of _parse_budgets are automatic)."""
    out = set()
    for part in str(text or "").replace(";", ",").split(","):
        try:
            out.add(max(8, int(part)))
        except ValueError:
            pass
    return out


def _parse_crop(text):
    if not text:
        return None
    p = [int(v) for v in text.replace(" ", "").split(",")]
    if len(p) != 4:
        raise SystemExit("--crop must be x,y,w,h")
    return tuple(p)


def fine_search_seconds(palettes, dithers, modes, uniforms, seconds, seeds):
    """Rough time of the fine palette searches of a sweep (they look at a
    sample of tiles; with a dither there are three instead of one). The second
    plane has its own search, so its columns add nothing here."""
    times = len(uniforms) * int(seeds) * (1 + int(
        len(modes) > 1 and any(m in ("shadow", "both") for m in modes)))
    one = sum(2 + 5 * int(n) for n in palettes
              if int(n) < 2 or any(q == 0 for q in seconds))
    return float(one * times * sum(1.0 if d == "none" else 2.5 for d in dithers))


# the colour measures of a sweep, one column each: Lab and one per set of RGB
# weights (--rgb-weights, a list). A column is (palette search, measure): the
# search is always learn; (False, "lab") only shows in some saved sweeps.
RGB_WEIGHTS_DEFAULT = "2-4-1"


def parse_weight_sets(text):
    """'2-4-1; 3-6-1' (or with commas between the sets) -> ['2-4-1', '3-6-1']."""
    t = (text if text is not None else RGB_WEIGHTS_DEFAULT)
    t = str(t).replace(";", ",").replace("|", ",")
    out = []
    for part in t.split(","):
        part = part.strip()
        if not part:
            continue
        w = rgb_weights_text(parse_rgb_weights(part))
        if w not in out:
            out.append(w)
    return out


def engines_for(weights=None, lab=True):
    """The columns of a run, in order: Lab, then one per set of RGB weights."""
    return (([(True, "lab")] if lab else [])
            + [(True, "rgb:" + w) for w in parse_weight_sets(weights)])


def engine_label(e):
    learn, meas = e
    if not learn:
        return "Lab, plain search"
    if meas == "lab":
        return "Lab"
    w = meas.split(":", 1)[1]
    return f"RGB weights {w}"


def engine_of(v):
    return (bool(v.get("learn")), measure_name(v.get("measure") or "lab"))


def engine_suffix(learn, measure):
    """The end of a result's file name: nothing for Lab, _rgb2-4-1 and so on
    (some saved sweeps also have _new and _new_rgb)."""
    m = measure_name(measure)
    return "" if m == "lab" else "_rgb" + m.split(":", 1)[1]


def _engine_order(meta):
    """The columns of a saved sweep, in the order they were made."""
    seen = []
    for v in meta.get("variants", []):
        e = engine_of(v)
        if e not in seen:
            seen.append(e)
    want = [(False, "lab")] + engines_for(meta.get("rgb_weights") or "")
    return ([e for e in want if e in seen]
            + sorted((e for e in seen if e not in want), key=lambda e: (e[0], e[1])))


def _remeasure(rgb, var, resp):
    """The numbers of a result made with another colour measure, measured
    the usual way, so every column of the gallery is on the same ruler."""
    keep = metric_keep(rgb, resp, var["shadow_mask"])
    prev = var["rgb"]
    m = metrics(rgb[keep], prev[keep]) if keep.any() else {
        "de_mean": 0.0, "de_p95": 0.0, "de_max": 0.0}
    seen = (m["de_mean"] if not uses_dither(resp) else
            (percebido(rgb, prev, keep) if keep.any() else 0.0))
    var.update(de_mean=m["de_mean"], de_p95=m["de_p95"], de_max=m["de_max"],
               de_perceived=seen)
    if var.get("rgb_hl") is not None and keep.any():
        var["de_hl"] = metrics(rgb[keep], var["rgb_hl"][keep])["de_mean"]
    return var


def learn_search_seconds(width, height, palettes, dithers, modes, uniforms, seeds):
    """Rough extra time of the new palette search (compare mode): a few
    seconds per palette search at 320x224, about three times that with dots."""
    mp = float(width) * float(height) / 1_000_000.0
    times = len(uniforms) * int(seeds) * (1 + int(
        len(modes) > 1 and any(m in ("shadow", "both") for m in modes)))
    one = sum(mp * (25.0 + 20.0 * int(n)) for n in palettes)
    return float(one * times * sum(1.0 if d == "none" else 3.0 for d in dithers))


def estimate_sweep_seconds(width, height, samples, info=None, budgets=None,
                           n_palettes=1, second_searches=0, fine=0.0):
    """Rough estimate measured on v2.3 (numba, per-view reduction).

    - palette optimization, cached once per palette count: ~10 s per MP;
    - dither + paint + metrics, every sample: ~2 s per MP;
    - tile reduction, only for samples whose budget is below the worst view
      of the source: ~3e-5 s x unique source tiles x tiles to cut.
    Without the source analysis (info) it falls back to the paint cost only.
    """
    mp = float(width) * float(height) / 1_000_000.0
    t = 10.0 * mp * max(1, int(n_palettes)) + 2.0 * mp * float(samples)
    # v2.19: the palettes of two planes are searched colour by colour, on a
    # sample of tiles (so the size of the picture hardly matters)
    t += 15.0 * int(second_searches) + float(fine)
    if info and budgets:
        peak = float(info.get("pior_tela", 0))
        uniq = float(info.get("tiles_unicos", info.get("tiles", 0)))
        per_budget = float(samples) / len(budgets)
        for b in budgets:
            cut = max(0.0, peak - float(b))
            t += per_budget * 3e-5 * uniq * cut
    return t


def shadow_hl_html(v):
    """Shadow tiles and the (not exported) highlight estimate of one cell."""
    out = ""
    if v.get("export"):
        out += (f'<br><a href="{html.escape(v["export"])}" target="_blank" '
                f'rel="noopener">files (.res, .pal, map)</a>')
    if v.get("shadow_tiles"):
        out += f'<br>shadow {v["shadow_tiles"]} tiles'
        if v.get("jump") is not None:
            out += (f'<br>normal/shadow jump <b>{v["jump"]:.1f}</b> dE on '
                    f'{100 * v.get("jump_share", 0):.0f}% of the picture')
    if v.get("front_cells"):
        out += (f'<br>two planes: back {v["back_tiles"]} + front {v["front_tiles"]} tiles, '
                f'{v["front_cells"]} cells with 2 palettes')
        if not v.get("vram_ok", True):
            out += ' · <b class="warn">does not fit the video memory</b>'
    hs = v.get("hl_sprites")
    if hs is not None:
        if not hs["sprites"]:
            out += "<br>highlight: no gain"
        else:
            ok = "fits" if hs["fits"] else "<b>does not fit</b>"
            link = (f' <a href="{html.escape(v["hl_thumb"])}" target="_blank" '
                    f'rel="noopener">preview</a>' if v.get("hl_thumb") else "")
            out += (f'<br>highlight (not exported): dE {v["de_hl"]:.2f}{link}<br>'
                    f'{hs["sprites"]} sprites · view {hs["view_max"]}/80 · '
                    f'line {hs["line_max"]}/20, {hs["line_px_max"]}/320 px · {ok}')
    return out


def _write_sweep_html(out, meta, rgb):
    """Static gallery: one table per tile budget, palettes/modes x dither."""
    specs = meta.get("dither_specs")
    if not specs:
        specs = [{"dither": d, "strength": meta.get("strength", "full"),
                  "column": d} for d in meta["dithering"]]
    columns = [s["column"] for s in specs]
    mt = meta.get("max_tiles")
    if meta.get("budgets"):
        budgets = meta["budgets"]
    elif isinstance(mt, (list, tuple)):
        budgets = list(mt)
    elif mt:
        budgets = [mt]
    else:
        budgets = [None]
    for v in meta["variants"]:
        v.setdefault("column", v.get("dithering"))
        mt0 = (mt[0] if isinstance(mt, (list, tuple)) and mt else
               (mt if mt else None))
        v.setdefault("max_tiles", mt0)
    pan = meta.get("pan", meta.get("width", 0) > 320 or meta.get("height", 0) > 224)
    modes = meta["modes"]
    palettes = meta["palettes"]
    base_seed = int((meta.get("args") or {}).get("seed") or 0)
    seeds = meta.get("seeds") or [base_seed]
    rows_of = [(m, sd) for m in modes for sd in seeds]
    crop = meta["crop"]
    cap_scope = meta.get("cap_scope", "view")
    unit = "total" if cap_scope == "image" else "peak"
    tables = []
    compare = bool(meta.get("compare"))
    engines = _engine_order(meta)

    def one_cell(v, col, mode, ref=None):
        href = v["full"] or v["thumb"]
        src = href
        cap = " CAP!" if not v["cap_ok"] else ""
        perc = v.get("de_perceived", v["de_mean"])
        kb = v.get("kb_total")
        if kb is None:
            kb = (v["bytes_tiles"] + v["bytes_map"] + 32 * v["palettes"]) / 1024.0
        tag = ""
        if compare:
            e = engine_of(v)
            tag = (f'<div class="eng{"" if e == (False, "lab") else " new"}">'
                   f'{html.escape(engine_label(e))}</div>')
        vs = ""
        if ref is not None:
            dp = perc - ref.get("de_perceived", ref["de_mean"])
            cls = "good" if dp < -0.005 else ("bad" if dp > 0.005 else "same")
            dt = v["tiles"] - ref["tiles"]
            vs = (f'<br>vs {html.escape(engine_label(engine_of(ref)))}: <b class="{cls}">perc {dp:+.2f}</b> · '
                  f'dE {v["de_mean"] - ref["de_mean"]:+.2f} · tiles {dt:+d}')
        return (f'<td>{tag}<div class="view"><a href="{html.escape(href)}" '
                f'target="_blank" rel="noopener">'
                f'<img src="{html.escape(src)}" alt="{html.escape(col)} '
                f'{html.escape(mode)}" loading="lazy" draggable="false" '
                f'style="cursor:zoom-in"></a></div>'
                f'<div class="m"><b>{v["tiles"]}</b> tiles · '
                f'<b>{kb:.1f} KB</b> total<br>'
                f'dE mean {v["de_mean"]:.2f} · <b>perc {perc:.2f}</b>'
                f' · p95 {v["de_p95"]:.1f}<br>'
                f'{unit} {v["peak"]}{cap}{vs}'
                f'{shadow_hl_html(v)}'
                f'<br><span class="nm">{html.escape(variant_stem(v))}</span>'
                f'</div></td>')
    for vq in budgets:
        by_key = {(v["palettes"], v.get("max_tiles"), v["column"], v["mode"],
                   v.get("seed", base_seed), engine_of(v)): v
                  for v in meta["variants"] if v.get("max_tiles") == vq}
        rows = []
        for n in palettes:
            for mi, (mode, sd) in enumerate(rows_of):
                cells = []
                for col in columns:
                    cur = by_key[(n, vq, col, mode, sd, engines[0])]
                    cells.append(one_cell(cur, col, mode))
                    for e in engines[1:]:
                        cells.append(one_cell(by_key[(n, vq, col, mode, sd, e)],
                                              col, mode, cur))
                label = (f'<th class="pal" rowspan="{len(rows_of)}">{n} palette'
                         f'{"s" if n > 1 else ""}</th>' if mi == 0 else "")
                mode_txt = html.escape(mode) + (f"<br>seed {sd}" if len(seeds) > 1 else "")
                rows.append(f'<tr>{label}<th class="mode">{mode_txt}</th>'
                            + "".join(cells) + "</tr>")
        header = "".join(f'<th colspan="{len(engines)}">{html.escape(c)}'
                         + ((" · " + " | ".join(engine_label(e) for e in engines))
                            if compare else "") + "</th>"
                         for c in columns)
        unit_label = ("max tiles total" if cap_scope == "image"
                      else "max tiles/view")
        tables.append(
            f"<h2>{unit_label}: {vq if vq is not None else 'no cap'}</h2>\n"
            f"<table><tr><th>palettes</th><th>mode</th>{header}</tr>\n"
            + "".join(rows) + "\n</table>")
    css = """
    body{background:#16161a;color:#ddd;font:13px/1.4 system-ui,sans-serif;margin:16px}
    h1{font-size:18px} h2{font-size:15px;margin-top:24px}
    table{border-collapse:collapse;margin:8px 0 18px}
    th,td{border:1px solid #333;padding:4px;vertical-align:top;text-align:center}
    th{background:#222;position:sticky;top:0;z-index:2}
    th.pal{background:#2a2a33;min-width:52px}
    th.mode{background:#202028;min-width:70px}
    img{image-rendering:pixelated;display:block}
    .view{width:320px;height:240px;overflow:auto;border:1px solid #333;
          background:#000;display:block}
    .view img{max-width:none;max-height:none;width:auto;height:auto}
    .m{font-size:10px;color:#9ab;white-space:nowrap;line-height:1.45}
    .warn{color:#f88}
    .nm{color:#678;user-select:all}
    details{margin-top:18px} summary{cursor:pointer;color:#8cf}
    .eng{font-size:11px;color:#bbb;background:#2a2a2a;margin-bottom:3px}
    .eng.new{color:#ffe08a;background:#3a3420}
    .good{color:#6f6} .bad{color:#f77} .same{color:#aaa}
    .cmp{background:#2a2614;border:1px solid #665a20;padding:6px 10px;color:#ffe9a8}
    """
    summary = (f"{meta['width']}x{meta['height']} px · {len(meta['variants'])} "
               f"variants · {meta['seconds']}s · crop x={crop[0]} y={crop[1]} "
               f"{crop[2]}x{crop[3]} · "
               f"{'pan background' if pan else 'static image'}")
    if meta.get("resize", "none") != "none":
        summary += f" · resized {meta['resize']} ({meta.get('resize_method', 'nearest')})"
    summary += f" · brightness gain x{float(meta.get('gain') or 1):.2f}"
    if float(meta.get("color_weight", 1.0)) != 1.0:
        summary += f" · colour weight {float(meta['color_weight']) * 100:.0f}%"
    if float(meta.get("solid_pref", 0.5)) != 0.5:
        summary += f" · solid colour preference {float(meta['solid_pref']) * 100:.0f}%"
    if (meta.get("uniforms") or [0.0]) != [0.0]:
        summary += (" · normal/shadow uniformity "
                    + ", ".join(f"{round(u * 100)}%" for u in meta["uniforms"])
                    + " (jump = dE between the normal and the shadow side of one "
                    "source colour)")
    if any(v.get("front_cells") for v in meta["variants"]):
        summary += (" · second plane: plane A over plane B, two palettes on one tile"
                    " (the tile counts add both planes; a typed cap is for the two; "
                    "with an automatic one the front plane takes what the video "
                    "memory still holds)")
    if meta.get("fine"):
        summary += " · fine palette search"
    if meta.get("regions"):
        # plain text: the whole summary is escaped when it is written
        summary += " · regions (the rest follows the sweep): " + "; ".join(
            f"{line} ({rc.get('tiles', 0)} tiles)"
            for rc, line in zip(meta["regions"], region_summary(
                [region_recipe(r) for r in meta["regions"]])))
    if meta.get("scroll_margin"):
        summary += " · tile cap with scroll margin (+1 tile row and column)"
    if meta.get("grey_mode"):
        summary += (" · <b>grey mode</b> (measured as the grey a monochrome filter "
                    "shows: view it through the filter)")
    if meta.get("palette_file"):
        summary += " · palettes from " + html.escape(
            "; ".join(os.path.basename(p) for p in meta["palette_file"]))
    warn = ""
    if compare:
        warn += ('<p class="cmp"><b>Colour measures side by side.</b> '
                 + 'Every result was made once per colour measure: '
                 + html.escape(", ".join(engine_label(e) for e in engines))
                 + '. The RGB weights (red-green-blue) measure colours as sRGB '
                 'instead of Lab. Every column is measured in Lab, so the numbers '
                 'favour the Lab column; your eye decides. '
                 + "<br>".join(html.escape(x) for x in compare_lines(meta["variants"],
                                                                  meta.get("rgb_weights")))
                 + '</p>')
    if meta["width"] > 512 or meta["height"] > 512:
        warn = ("<p class=\"warn\">WARNING: the image is above 512x512. "
                "No split: the plane limit is ignored.</p>")
    ref_full = os.path.join(out, "reference_full.png")
    ref_src = "reference_full.png" if os.path.exists(ref_full) else "reference.png"
    full_note = ("" if meta.get("full_images") else
                 " Full-size PNGs were not generated; the windows show the "
                 "thumbnail. Use --full (CLI) or the GUI checkbox.")
    doc = f"""<!doctype html><html lang="en"><meta charset="utf-8">
<title>sweep - {html.escape(os.path.basename(meta['source']))}</title>
<style>{css}</style>
<h1>sweep - {html.escape(os.path.basename(meta['source']))}</h1>
<p>{html.escape(summary)}<br>
palettes: {palettes} · dither: {meta['dithering']} · strengths: {meta.get('strengths')} · modes: {modes}<br>
budgets: {budgets} · cap scope: {cap_scope} · auto max {meta.get('auto_max')} / 75% {meta.get('auto_75')}<br>
palette optimized with dither <b>{'each variant' + chr(39) + 's own' if meta['palette_dither'] == 'same' else meta['palette_dither']}</b>; highlight/both are
measured previews (sprite PAL3 index 14), not tile attributes.<br>
<b>tiles</b> = unique 8x8 tiles in the whole image · <b>KB total</b> = tiles +
map + palettes (raw, before compression) · <b>dE mean</b> = per-pixel ·
<b>dE perc</b> = 4x4 block average (what the eye blends).</p>
{warn}
<p>Each window is a 320x240 viewport over the full-size image.
Scroll or drag any window to pan all of them together; click an image to open
the full PNG in a new browser tab. <label><input type="checkbox" id="sync"
checked> synchronize scroll</label>{html.escape(full_note)}</p>
<p><b>reference</b>:</p>
<div class="view"><a href="{ref_src}" target="_blank" rel="noopener">
<img src="{ref_src}" alt="reference" loading="lazy" draggable="false" style="cursor:zoom-in"></a></div>
{''.join(tables)}
<script>
const sync = document.getElementById('sync');
const views = Array.from(document.querySelectorAll('.view'));
let lock = false;
for (const v of views) {{
  v.addEventListener('scroll', () => {{
    if (!sync.checked || lock) return;
    lock = true;
    const x = v.scrollLeft, y = v.scrollTop;
    for (const o of views) if (o !== v) {{ o.scrollLeft = x; o.scrollTop = y; }}
    requestAnimationFrame(() => {{ lock = false; }});
  }});
}}
</script>
<details><summary>full metrics (JSON/CSV in the folder)</summary>
<pre>{html.escape(json.dumps(meta, ensure_ascii=False, indent=2)[:20000])}</pre>
</details>
</html>"""
    open(os.path.join(out, "sweep.html"), "w", encoding="utf-8").write(doc)


# v2.16: what to do over the 512 px plane (same choices as the Background tool)
OVERSIZE = ("none", "resize", "split")


def parse_segment(text):
    """'x,y,w,h' (pixels of the prepared image) -> tuple, or None."""
    if text in (None, "", "none"):
        return None
    try:
        v = tuple(int(p) for p in str(text).replace(" ", "").split(","))
    except ValueError:
        v = ()
    if len(v) != 4 or v[0] < 0 or v[1] < 0 or v[2] < 8 or v[3] < 8 \
            or any(p % 8 for p in v):
        raise SystemExit(f"segment {text!r}: use x,y,w,h in multiples of 8")
    return v


def _sweep_split(a, w, h):
    """One sweep per segment of an image over the plane limit.

    The cuts are the Background tool's (segments_of: as few pieces as fit,
    as even as they can be, on multiples of 8). Each segment is a sweep of its
    own, in its own folder, with the gain, backdrop and transparency of the
    whole image; split.json and split.html list them."""
    base_name = os.path.splitext(os.path.basename(a.source))[0]
    raw_out = os.path.normpath(a.out or os.path.join(os.getcwd(), f"sweep_{base_name}"))
    out = (raw_out if os.path.abspath(raw_out) == os.getcwd()
           else make_unique_dir(raw_out))
    os.makedirs(out, exist_ok=True)
    segs = segments_of(h, w)
    print(f"\nplane limit: {w}x{h} -> {len(segs)} segment(s), one sweep each")
    plan = []
    for i, (x0, x1, y0, y1) in enumerate(segs, 1):
        name = f"seg{i:02d}_{x1 - x0}x{y1 - y0}"
        print(f"\n======== segment {i}/{len(segs)}: {x1 - x0}x{y1 - y0} at ({x0},{y0})")
        b = argparse.Namespace(**vars(a))
        b.segment = f"{x0},{y0},{x1 - x0},{y1 - y0}"
        b.out = os.path.join(out, name)
        cmd_sweep(b)
        plan.append({"name": name, "x": x0, "y": y0, "width": x1 - x0, "height": y1 - y0,
                     "folder": os.path.abspath(b.actual_out)})
    with open(os.path.join(out, "split.json"), "w", encoding="utf-8") as f:
        json.dump({"source": os.path.abspath(a.source), "width": w, "height": h,
                   "plane_max": PLANE_MAX, "segments": plan}, f, ensure_ascii=False, indent=2)
    rows = "".join(
        f'<li><a href="{html.escape(os.path.relpath(p["folder"], out).replace(os.sep, "/"))}'
        f'/sweep.html">{html.escape(p["name"])}</a> - {p["width"]}x{p["height"]} '
        f'at ({p["x"]},{p["y"]})</li>' for p in plan)
    with open(os.path.join(out, "split.html"), "w", encoding="utf-8") as f:
        f.write(f"<!doctype html><meta charset='utf-8'><title>split - "
                f"{html.escape(base_name)}</title><h1>{html.escape(base_name)}: "
                f"{w}x{h} in {len(plan)} segments</h1><ul>{rows}</ul>")
    print(f"\nsplit plan: {os.path.join(out, 'split.json')}")
    for p in plan:
        print(f"  {p['name']}: {p['folder']}")
    # the window opens and exports from one sweep folder: the first segment
    setattr(a, "actual_out", plan[0]["folder"])
    setattr(a, "split_out", out)
    return 0


def _sweep_inputs(a):
    """The prepared source and the shared answers of a sweep.

    Used by the sweep and by the export of one variant, so a variant exported
    later is computed from exactly the same picture, backdrop and options.
    """
    bg = parse_fill(a.bg_color)
    rgb0 = load(a.source, bg)
    # v2.18: regions marked on the source follow every resize, pad and cut
    regions = None
    marks = None
    if getattr(a, "regions", None):
        regions = load_regions(a.regions)
        marks = regions["mask"]
        if marks.shape != rgb0.shape[:2]:
            raise SystemExit(
                f"the regions were marked on a {marks.shape[1]}x{marks.shape[0]} "
                f"picture, but the source is {rgb0.shape[1]}x{rgb0.shape[0]}: "
                "open Regions and mark this picture again")
    # v2.12: optional resize before the padding (same rule as the Background tool)
    resize = resize_text(getattr(a, "resize", None))
    method = resize_method(getattr(a, "resize_method", None))
    rgb0 = resize_to(rgb0, resize, method)
    if marks is not None:
        marks = mask_resize(marks, rgb0.shape)
    rgb0, _ = apply_pad(rgb0, a)
    if marks is not None:
        marks = mask_pad(marks, rgb0.shape)
    if rgb0.shape[0] % 8 or rgb0.shape[1] % 8:
        raise SystemExit(f"image sides must be multiples of 8: "
                         f"{rgb0.shape[1]}x{rgb0.shape[0]}")
    # v2.16: over the 512 px plane - keep (none), shrink to fit or split (the
    # split runs one sweep per segment, see _sweep_split)
    oversize = getattr(a, "oversize", None) or "none"
    if oversize not in OVERSIZE:
        raise SystemExit(f"--oversize {oversize}: use one of {', '.join(OVERSIZE)}")
    if oversize == "resize" and max(rgb0.shape[:2]) > PLANE_MAX:
        rgb0 = scale_to_fit(rgb0, method=method)
        if marks is not None:
            marks = mask_resize(marks, rgb0.shape)
        rgb0, _ = apply_pad(rgb0, a)
        if marks is not None:
            marks = mask_pad(marks, rgb0.shape)
    gain = parse_gain(a.gain, rgb0)
    rgb = prepare(rgb0, gain, float(a.brightness or 0))
    if a.backdrop == "color" and a.backdrop_color:
        chave = parse_fill(a.backdrop_color)
    else:
        chave = border_key(rgb)
    key_src = [int(v) for v in np.asarray(chave).reshape(-1)[:3]]
    chave = snap_md(np.asarray(chave, np.float64).reshape(1, 1, 3))[0, 0]
    key = [int(v) for v in chave]
    if a.backdrop == "color" and a.backdrop_color:
        key_holes, why = True, "colour chosen by the author"
    else:
        key_holes, _, why = backdrop_is_real(rgb, key_src, a.source)
    # v2.16: one segment of a split image. Gain, backdrop and transparency
    # come from the WHOLE image above, so the segments match each other.
    full_size = (rgb.shape[1], rgb.shape[0])
    seg = parse_segment(getattr(a, "segment", None))
    if seg is not None:
        x0, y0, sw_, sh_ = seg
        if x0 + sw_ > rgb.shape[1] or y0 + sh_ > rgb.shape[0]:
            raise SystemExit(f"segment {seg} is outside the {rgb.shape[1]}x"
                             f"{rgb.shape[0]} image")
        rgb = np.ascontiguousarray(rgb[y0:y0 + sh_, x0:x0 + sw_])
        if marks is not None:
            marks = np.ascontiguousarray(marks[y0:y0 + sh_, x0:x0 + sw_])
    w, h = rgb.shape[1], rgb.shape[0]
    pan = (w > 320 or h > 224)
    cap_scope = a.cap_scope if a.cap_scope != "auto" else ("view" if pan else "image")
    resp = {
        "palettes": None, "palette_file": None, "mode": None,
        "transparency": True, "dithering": None,
        "dither_strength": None, "scroll": pan, "resize": resize,
        "resize_method": method,
        "max_tiles": None, "cap_scope": cap_scope,
        "backdrop": a.backdrop, "backdrop_rgb": a.backdrop_color,
        "oversize": oversize, "gain": gain, "brightness": float(a.brightness or 0),
        "key": key, "key_src": key_src, "view_height": view_height_px(),
        "scroll_margin": scroll_margin(),
        "key_holes": bool(key_holes),
    }
    resp["sprite"] = transparent_fraction(a.source) > 0.05
    # v2.10: flat dark shadow regions ringed by bright detail go normal, on
    # one solid colour, instead of a dotted halo (--shadow-dotted-edges = old)
    resp["shadow_clean"] = not bool(getattr(a, "shadow_dotted_edges", False))
    # v2.11: a flat shape with a sharp outline (a door) is never split between
    # normal and shadow tiles (--shadow-free-contours = old, each tile alone)
    resp["shadow_contour"] = not bool(getattr(a, "shadow_free_contours", False))
    if regions is not None:
        resp["regions"] = region_resp(marks, regions["recipes"])
    # v2.19: go on from the usual palettes, colour by colour (slower)
    resp["fine"] = bool(getattr(a, "fine", False))
    # v2.21: the palette search of the old test build ("new") is the default;
    # each result says it again (learn), so old sweeps export as they were
    resp["learn"] = True
    return dict(rgb=rgb, gain=gain, pan=pan, cap_scope=cap_scope, key=key,
                regions=regions,
                resize=resize, resize_method=method, oversize=oversize,
                segment=seg, full_size=full_size,
                key_src=key_src, key_holes=key_holes, why=why, resp=resp)


def build_base(rgb, pals, resp, vq=None, seed=0):
    """Tile base shared by the modes of one group: no preview effects.

    The expensive part (palette assignment, dedup, cap reduction, rebuild) is
    done once per (palettes, dither, vq, shadow planned). With shadow planned
    (resp mode shadow/both) the shadow tiles are chosen here, with the dither
    and before the reduction; normal/highlight share a base without it.
    """
    h, w = rgb.shape[:2]
    two = second_build(rgb, pals, resp, vq, seed)
    if two is not None:
        return _two_plane_base(rgb, pals, resp, two)
    idx, tile_pal, _ = assign_palettes(rgb, pals, resp)
    eff = eff_pals(pals, resp)
    idx, tile_pal, uniq, tilemap, rec, peak = reduce_for_cap(
        idx, eff, tile_pal, resp, vq, seed)
    rows = np.repeat(np.repeat(tile_pal, 8, 0), 8, 1)
    painted = np.asarray(eff, np.uint8)[rows, rec]
    tile_pal, shadow_mask = split_tile_pal(tile_pal, len(pals))
    if shadow_on(resp) and shadow_mask is None:
        shadow_mask = np.zeros(tile_pal.shape, bool)
    painted[rec == 0] = backdrop_shown(pals, rec, shadow_mask)
    jump = None
    if shadow_mask is not None and shadow_mask.any():
        keep = metric_keep(rgb, resp, shadow_mask)
        jump = normal_shadow_jump(rgb, painted, np.repeat(np.repeat(
            shadow_mask, 8, 0), 8, 1), ~keep)
    return {"idx": idx, "tile_pal": tile_pal, "uniq": uniq, "tilemap": tilemap,
            "jump": jump,
            "rec": rec, "painted": painted, "tiles": len(uniq),
            "peak": peak, "bytes_tiles": int(len(uniq)) * 32,
            "bytes_map": int((h // 8) * (w // 8) * 2),
            "shadow_mask": shadow_mask,
            "palette_usage": np.bincount(tile_pal.reshape(-1),
                                         minlength=len(pals)).tolist()}


def _two_plane_base(rgb, pals, resp, two):
    """The same record as build_base for a picture made of two planes."""
    h, w = rgb.shape[:2]
    back, front = two["idx"], two["front"]
    uniq, tilemap = dedup(to_tiles(back))
    nfront = len(dedup(to_tiles(front))[0])
    shadow_mask = two["shadow_mask"]
    if shadow_on(resp) and shadow_mask is None:
        shadow_mask = np.zeros(two["tile_pal"].shape, bool)
    both = two["idx_both"]
    painted = np.asarray(eff_pals(pals, resp), np.uint8)[two["rows_both"], both]
    painted[both == 0] = backdrop_shown(pals, both, shadow_mask)
    jump = None
    if shadow_mask is not None and shadow_mask.any():
        keep = metric_keep(rgb, resp, shadow_mask)
        jump = normal_shadow_jump(rgb, painted, np.repeat(np.repeat(
            shadow_mask, 8, 0), 8, 1), ~keep)
    return {"idx": back, "tile_pal": two["tile_pal"], "uniq": uniq, "tilemap": tilemap,
            "jump": jump, "rec": back, "painted": painted,
            "both": both, "rows": two["rows_both"] % len(pals),
            "front": front, "front_pal": two["front_pal"],
            "front_cells": two["front_cells"], "front_tiles": nfront,
            "back_tiles": len(uniq), "back_peak": window_peak_of(back)[0],
            "tiles": len(uniq) + nfront, "peak": two["peak"],
            "bytes_tiles": (len(uniq) + nfront) * 32,
            "bytes_map": 2 * int((h // 8) * (w // 8) * 2),
            "shadow_mask": shadow_mask,
            "palette_usage": np.bincount(two["tile_pal"].reshape(-1),
                                         minlength=len(pals)).tolist()}


def export_variant(folder, name, base, var, pals, resp, stem, res_dir=None):
    """Write the files of one sweep variant, the same set the md_fundo emit
    step writes: indexed PNG (palette and priority bits), .pal files, .res,
    map JSON, preview and report.md (with the C code).

    The variant is packed as a one-sample samples.json and handed to do_emit,
    so the files are exactly the ones md_fundo exports.
    """
    os.makedirs(folder, exist_ok=True)
    sm = var.get("shadow_mask")
    write_indexed_png(base["rec"], pals, os.path.join(folder, "1_idx.png"),
                      base["tile_pal"], sm)
    Image.fromarray(var["rgb"]).save(os.path.join(folder, "1.png"))
    sample = {
        "n": 1, "letter": "A", "label": stem, "recipe": "sweep",
        "palettes": [np.asarray(p, np.uint8).tolist() for p in pals],
        "tile_pal": np.asarray(base["tile_pal"]).tolist(),
        "palette_usage": base["palette_usage"], "vq": resp.get("max_tiles"),
        "tiles": base["tiles"], "bytes_tiles": base["bytes_tiles"],
        "bytes_map": base["bytes_map"],
        "tilemap": np.asarray(base["tilemap"]).tolist(),
        "shadow_rows": (["".join("1" if v else "0" for v in row) for row in sm]
                        if sm is not None and np.any(sm) else None),
        "dither": resp.get("dithering"), "de_mean": var["de_mean"],
        "de_p95": var["de_p95"], "de_max": var["de_max"],
        "de_perceived": var["de_perceived"], "image": "1.png", "indexed": "1_idx.png",
    }
    if base.get("front_cells"):
        # plane A: an image of its own over the same palettes. Its empty tiles
        # are low priority, so they never switch the shadow of plane B off.
        blank = ~(base["front"] > 0).reshape(
            sm_shape(base)[0], 8, sm_shape(base)[1], 8).any(axis=(1, 3))
        low = blank if sm is None else (blank | np.asarray(sm, bool))
        write_indexed_png(base["front"], pals, os.path.join(folder, "1_front_idx.png"),
                          base["front_pal"], low)
        sample.update(front_indexed="1_front_idx.png", front_cells=base["front_cells"],
                      front_tiles=base["front_tiles"], back_tiles=base["back_tiles"],
                      front_pal=np.asarray(base["front_pal"]).tolist(),
                      front_used=["".join("0" if v else "1" for v in row) for row in blank],
                      two_peak=[int(v) for v in base["peak"]])
    answers = {k: v for k, v in resp.items() if isinstance(v, (str, int, float, bool, list, type(None)))}
    path = os.path.join(folder, "samples.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"source": resp.get("source", ""), "answers": answers,
                   "samples": [sample]}, f)
    # v2.16: the .res, palettes, map and indexed PNG go to res_dir when given
    # (the project's res folder), else to res/ inside the export folder
    res = os.path.join(res_dir or os.path.join(folder, "res"), f"{name}.res")
    with contextlib.redirect_stdout(io.StringIO()):
        do_emit(path, name, res, resp, "1")
    return res


def sm_shape(base):
    return np.asarray(base["tile_pal"]).shape


def render_variant(rgb, base, pals, resp, mode):
    """One mode from a shared base: normal, shadow, highlight or both."""
    # v2.19: with two planes, the colour index and the palette of every pixel
    rec = base.get("both", base["rec"])
    rows = base.get("rows")
    tile_pal = base["tile_pal"]
    painted = base["painted"].copy()

    shadow_mask, hl_tiles, hl_gain, hl_img, hl_win = None, 0, 0.0, None, None
    planned = base.get("shadow_mask")
    if planned is not None and mode in ("shadow", "both"):
        # shadow already chosen with the palettes; only highlight is measured
        new, shadow_mask = painted, planned
        if mode == "both":
            _, _, hl_tiles, hl_gain, hl_img, hl_win = vdp_effects(
                rgb, rec, tile_pal, pals, painted, "highlight", planned, rows=rows)
    elif mode in ("shadow", "highlight", "both"):
        new, shadow_mask, hl_tiles, hl_gain, hl_img, hl_win = vdp_effects(
            rgb, rec, tile_pal, pals, painted, mode,
            force=region_force(resp, rec.shape[0] // 8, rec.shape[1] // 8),
            rows=rows)
    else:
        new = painted

    # v2.4 and earlier measured "highlight" and "both" on the best-case
    # highlight overlay, which a plane cannot export. The dE is now always the
    # exported image; the highlight overlay gets de_hl and the sprite count.
    prev = new.copy()
    prev[rec == 0] = backdrop_shown(pals, rec, shadow_mask)
    # backdrop taken from the SOURCE (v1 dropped every pixel that came out as
    # index 0, hiding art lost to the backdrop); perceived on the 2-D image
    # (v1 passed a flat pixel list, so it always equalled the mean)
    keep = metric_keep(rgb, resp, shadow_mask)
    m = metrics(rgb[keep], prev[keep]) if keep.any() else {
        "de_mean": 0.0, "de_p95": 0.0, "de_max": 0.0}
    if not uses_dither(resp):
        seen = m["de_mean"]
    else:
        seen = percebido(rgb, prev, keep) if keep.any() else 0.0
    hl_sprites, de_hl, rgb_hl = None, None, None
    if hl_img is not None:
        hl_sprites = highlight_sprites(hl_win)
        rgb_hl = hl_img
        if keep.any():
            de_hl = metrics(rgb[keep], hl_img[keep])["de_mean"]
    return {"rgb": prev, "de_mean": m["de_mean"], "de_p95": m["de_p95"],
            "de_max": m["de_max"], "de_perceived": seen,
            "shadow_mask": shadow_mask, "hl_tiles": hl_tiles,
            "hl_gain": hl_gain, "hl_sprites": hl_sprites, "de_hl": de_hl,
            "rgb_hl": rgb_hl}


# --------------------------------------------------------------------------
# parallel workers (v2.9)
# --------------------------------------------------------------------------
# Every variant (one palette count x dither x budget x shadow group) is
# independent, and the slow part - the tile reduction - runs on one core. So
# the sweep spreads the palettes and then the variants over worker processes.
# Each worker gets the source picture once (initializer) and writes its own
# thumbnails, full previews and exports; the parent only collects the records
# and prints the progress. Results are identical to the one-process run.
_STATE = {}
_ACTIVE_POOL = None
WORKER_RAM_GB = 1.6      # peak memory of one worker per megapixel (measured: 1.66 GB at 1.07 MP)


def _set_active_pool(p):
    global _ACTIVE_POOL
    _ACTIVE_POOL = p


def stop_sweep():
    """Kill the worker processes of a running sweep (used when the window closes)."""
    p = _ACTIVE_POOL
    if p is None:
        return
    for proc in list(getattr(p, "_processes", {}).values()):
        try:
            proc.terminate()
        except Exception:
            pass


def _free_ram_gb():
    try:
        import ctypes

        class MS(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
        m = MS()
        m.dwLength = ctypes.sizeof(MS)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
        return m.ullAvailPhys / 1024 ** 3
    except Exception:
        return 8.0


def sweep_workers(asked, n_jobs, rgb):
    """How many worker processes: the user's number, or auto.

    Auto = physical cores minus one, but no more than the free memory allows
    (WORKER_RAM_GB each, scaled by the picture size) and never more than the
    number of variants."""
    try:
        asked = int(asked or 0)
    except (TypeError, ValueError):
        asked = 0
    if asked > 0:
        sweep_workers.why = "chosen by hand"
        return max(1, min(asked, n_jobs))
    cpus = os.cpu_count() or 2
    cores = max(1, cpus // 2 if cpus >= 4 else cpus)
    mp_ = rgb.shape[0] * rgb.shape[1] / 1e6
    per = max(0.4, WORKER_RAM_GB * mp_)
    free = _free_ram_gb()
    by_ram = max(1, int((free - 0.5) / per))
    n = max(1, min(max(1, cores - 1), by_ram, n_jobs))
    sweep_workers.why = (f"{cores} cores, {free:.1f} GB of memory free, about "
                         f"{per:.1f} GB per process for this image")
    if n < min(cores - 1, n_jobs) and by_ram == n:
        sweep_workers.why += " - limited by memory: close other programs for more"
    return n


def _start_pool(workers, state):
    import concurrent.futures as cf
    import multiprocessing as mp_mod
    ctx = mp_mod.get_context("spawn")
    pool = cf.ProcessPoolExecutor(max_workers=workers, mp_context=ctx,
                                  initializer=_sweep_init, initargs=(state,))
    _set_active_pool(pool)
    return pool


def _as_done(pool, fn, items):
    import concurrent.futures as cf
    futs = {pool.submit(fn, it): it for it in items}
    for f in cf.as_completed(futs):
        yield futs[f], f.result()


def _sweep_init(state):
    _STATE.clear()
    _STATE.update(state)
    set_view_height(int(state.get("view_height") or 224))
    set_scroll_margin(state.get("scroll_margin", False))
    set_color_weight(state.get("color_weight", 1.0))
    set_solid_pref(state.get("solid_pref", 0.5))
    set_grey_mode(state.get("grey_mode", False))


def _sweep_palette_job(key_):
    n, plan, pd, strength, seed, uni, sec, learn, meas = key_
    st = _STATE
    r = dict(st["resp"])
    r["learn"] = bool(learn)
    r["palettes"] = n
    r["uniform"] = uni
    r["second"] = sec
    r["dithering"] = pd
    if strength is not None:
        r["dither_strength"] = strength
    r["mode"] = "shadow" if plan else "normal"
    t = time.time()
    set_color_space(meas)
    try:
        pals, _, _ = optimize_palettes(st["rgb"], r, seed=seed, rounds=st["rounds"])
    finally:
        set_color_space("lab")
    return [np.asarray(p, np.uint8) for p in pals], time.time() - t


def _sweep_variant_job(j):
    """One base (palettes x dither x budget x shadow group) and its modes."""
    st = _STATE
    rgb, out = st["rgb"], st["out"]
    n, dith, strength, column, vq, plan = (j["n"], j["dith"], j["strength"],
                                           j["column"], j["vq"], j["plan"])
    seed = int(j.get("seed", st["seed"]))
    uni = float(j.get("uniform", 0.0))
    sec = float(j.get("second", 0.0))
    auto = bool(j.get("cap_auto"))
    learn = bool(j.get("learn"))
    meas = j.get("measure") or "lab"
    pals = j["pals"]
    r = dict(st["resp"])
    r.update(palettes=n, dithering=dith, dither_strength=strength,
             mode="shadow" if plan else "normal", max_tiles=vq, uniform=uni,
             second=sec, cap_auto=auto)
    t = time.time()
    set_color_space(meas)
    try:
        base = build_base(rgb, pals, r, vq=vq, seed=seed)
    finally:
        set_color_space("lab")
    lines = [f"  base {n}p/{column}/t{vq}{' shadow' if plan else ''}"
             f"{' NEW' if learn else ''}{(' RGB ' + meas.split(':', 1)[1]) if meas != 'lab' else ''}"
             f"{f' seed {seed}' if seed else ''}: "
             f"{time.time() - t:.1f}s  {base['tiles']} tiles  peak {base['peak'][0]}"]
    recs = []
    x, y, cw, ch = st["crop"]
    x = max(0, min(x, rgb.shape[1] - 1))
    y = max(0, min(y, rgb.shape[0] - 1))
    cw = min(cw, rgb.shape[1] - x)
    ch = min(ch, rgb.shape[0] - y)
    for mode in j["modes"]:
        rr = dict(r)
        rr["mode"] = mode
        set_color_space(meas)
        try:
            var = render_variant(rgb, base, pals, rr, mode)
        finally:
            set_color_space("lab")
        if meas != "lab":
            _remeasure(rgb, var, rr)
        stem = (f"p{n}_{dith}_{strength}_t{vq}_{mode}" + (f"_s{seed}" if seed else "")
                + (f"_u{round(uni * 100)}" if uni else "")
                + (f"_d{round(sec * 100)}" if sec else "")
                + engine_suffix(learn, meas))
        thumb = os.path.join(st["thumbs"], stem + ".png")
        Image.fromarray(var["rgb"][y:y + ch, x:x + cw]).save(thumb)
        hl_thumb = None
        if var.get("rgb_hl") is not None:
            hl_thumb = os.path.join(st["thumbs"], stem + "_hl.png")
            Image.fromarray(var["rgb_hl"][y:y + ch, x:x + cw]).save(hl_thumb)
        full = None
        if st["full"]:
            full = os.path.join(st["full_dir"], stem + ".png")
            Image.fromarray(var["rgb"]).save(full)
        p = base["peak"]
        cap_ok = (base["tiles"] <= vq if st["cap_scope"] == "image" else p[0] <= vq)
        if base.get("front_cells") and auto:
            cap_ok = (base["back_tiles"] if st["cap_scope"] == "image"
                      else base["back_peak"]) <= vq
        kb = (base["bytes_tiles"] + base["bytes_map"] + 32 * n) / 1024.0
        rec = {
            "palettes": n, "dithering": dith, "strength": strength,
            "column": column, "max_tiles": vq, "mode": mode, "seed": seed,
            "learn": learn, "measure": meas,
            "tiles": base["tiles"], "bytes_tiles": base["bytes_tiles"],
            "bytes_map": base["bytes_map"],
            "peak": p[0], "peak_x0": p[1] * 8, "peak_y0": p[2] * 8,
            "peak_x1": p[3] * 8, "peak_y1": p[4] * 8,
            "de_mean": var["de_mean"], "de_p95": var["de_p95"],
            "de_max": var["de_max"], "de_perceived": var["de_perceived"],
            "uniform": uni, "second": sec, "cap_auto": auto,
            "front_cells": base.get("front_cells", 0),
            "front_tiles": base.get("front_tiles", 0),
            "back_tiles": base.get("back_tiles", base["tiles"]),
            "vram_ok": (p[0] <= tile_room(rgb.shape[1], rgb.shape[0])
                        if base.get("front_cells") else True),
            "jump": (base["jump"][0] if base.get("jump") is not None
                     and mode in ("shadow", "both") and plan else None),
            "jump_share": (base["jump"][1] if base.get("jump") is not None
                           and mode in ("shadow", "both") and plan else None),
            "shadow_tiles": (int(var["shadow_mask"].sum())
                             if var["shadow_mask"] is not None else 0),
            "hl_tiles": var["hl_tiles"], "hl_gain": var["hl_gain"],
            "de_hl": var.get("de_hl"), "hl_sprites": var.get("hl_sprites"),
            "hl_thumb": (os.path.relpath(hl_thumb, out).replace("\\", "/")
                         if hl_thumb else None),
            "palette_usage": base["palette_usage"],
            "bytes_total": base["bytes_tiles"] + base["bytes_map"] + 32 * n,
            "kb_total": round(kb, 1), "cap_ok": cap_ok,
            "thumb": os.path.relpath(thumb, out).replace("\\", "/"),
            "full": os.path.relpath(full, out).replace("\\", "/") if full else None,
        }
        if st["export"]:
            exp_dir = os.path.join(out, "export", stem)
            export_variant(exp_dir, c_name(st["base_name"]), base, var, pals,
                           dict(rr, source=st["source"]), stem)
            rec["export"] = os.path.relpath(os.path.join(exp_dir, "res"),
                                            out).replace("\\", "/")
        if var.get("hl_sprites") is not None:
            rec["hl_note"] = (f"{highlight_note(var['hl_sprites'])}; dE with it "
                              f"{var['de_hl']:.2f} (not exported)")
        recs.append(rec)
        lines.append(f"{stem}: dE {var['de_mean']:.2f} / perc "
                     f"{var['de_perceived']:.2f} · {kb:.1f} KB total")
    return recs, lines


def cmd_sweep(a):
    """Generate a comparison grid of setup answers, without asking per cell."""
    set_view_height(int(getattr(a, "view_height", None) or 224))
    set_scroll_margin(getattr(a, "scroll_margin", False) or False)
    palettes = [int(v) for v in _csv_list(a.palettes, None, "--palettes")]
    if any(p < 1 or p > 4 for p in palettes):
        raise SystemExit("--palettes must be between 1 and 4")
    dithers = _csv_list(a.dithering, DITHERS, "--dithering")
    modes = _csv_list(a.modes, MODES, "--modes")
    strengths = parse_strengths(a.dither_strength)
    # v2.14: variations - every combination again with seed, seed + 1, ...
    nvar = int(getattr(a, "variations", 1) or 1)
    if not 1 <= nvar <= 50:
        raise SystemExit("--variations must be between 1 and 50")
    seeds = [int(a.seed) + i for i in range(nvar)]

    # v2.17: normal/shadow uniformity, a list in % (one column each)
    uniforms = parse_uniforms(getattr(a, "uniform", None))
    # v2.19: the second plane, a list in % too
    seconds = parse_uniforms(getattr(a, "second", None), "--second")
    # "none" ignores the strength value; keep one column for it so the grid
    # does not contain identical variants (75 = the old "full", which a region
    # with its own dither and the sweep's strength still gets).
    dither_specs = []
    for d in dithers:
        if d == "none":
            dither_specs.append((d, "75", d))
        else:
            for s in strengths:
                dither_specs.append((d, s, f"{d}/{s}%"))

    # every dither column again for every uniformity (only the shadow rows
    # change with it)
    dither_specs = [(d, s, c if uniforms == [0.0] else
                     (f"{c} · uni {round(u * 100)}%" if u else f"{c} · uni 0%"), u)
                    for d, s, c in dither_specs for u in uniforms]
    dither_specs = [(d, s, c if seconds == [0.0] else
                     f"{c} · 2nd plane {round(q * 100)}%", u, q)
                    for d, s, c, u in dither_specs for q in seconds]
    inp = _sweep_inputs(a)
    rgb, gain, pan, cap_scope = inp["rgb"], inp["gain"], inp["pan"], inp["cap_scope"]
    key, key_holes, why, resp = inp["key"], inp["key_holes"], inp["why"], inp["resp"]
    w, h = rgb.shape[1], rgb.shape[0]
    if inp["oversize"] == "split" and inp["segment"] is None and max(w, h) > PLANE_MAX:
        return _sweep_split(a, w, h)

    # v2.13: colour weight of the dither choice (1 = normal)
    cweight = set_color_weight(getattr(a, "color_weight", None))
    # v2.16: dots vs solid colour preference (0.5 = normal)
    spref = set_solid_pref(getattr(a, "solid", None))
    # v2.14: grey mode - colours count only as the grey a monochrome filter shows
    greym = set_grey_mode(getattr(a, "grey", False) or False)
    if greym:
        print("\nGREY MODE: colours count only as the grey a monochrome filter shows "
              "(BlastEm levels, Rec.601). View the result through the filter.")
    # v2.13: fixed palettes from a file - no optimization, one palette count
    fixed, pal_notes = load_palette_set(getattr(a, "palette_file", None), key)
    if fixed is not None:
        if palettes != [len(fixed)]:
            print(f"\npalette file: {len(fixed)} palette{'s' if len(fixed) > 1 else ''}"
                  f" - the palette count {palettes} is replaced by {len(fixed)}")
        palettes = [len(fixed)]

    if w > 512 or h > 512:
        print(f"\nWARNING: {w}x{h} is above 512x512. No split: "
              "the plane limit is ignored, the ROM must handle it.")
    rs = (f"resized ({inp['resize']}, {inp['resize_method']})"
          if inp["resize"] != "none" else "no resize")
    if inp["segment"] is not None:
        sx, sy = inp["segment"][:2]
        fw, fh = inp["full_size"]
        sp = f"segment at ({sx},{sy}) of {fw}x{fh}"
    elif inp["oversize"] == "resize":
        sp = "shrunk to fit the plane when over 512"
    else:
        sp = "no split"
    print(f"\nmode: {'pan background' if pan else 'static image'} "
          f"({w}x{h}) · cap scope: {cap_scope} · {rs}, {sp}")

    info = preflight(rgb)
    print_preflight(info)
    auto_max = info["pior_tela"]
    budgets, auto_max, auto_75 = _parse_budgets(a.max_tiles, auto_max)
    typed = typed_budgets(a.max_tiles)
    total = len(palettes) * len(modes) * len(dither_specs) * len(budgets) * len(seeds)
    n_opt = len(palettes) * (len(dithers) if (getattr(a, "palette_dither", None)
                                             or "same") == "same" else 1)
    if fixed is not None:
        n_opt = 0
    n_sec = (0 if fixed is not None else
             sum(p > 1 for p in palettes) * len(dithers) * len(uniforms) * len(seeds)
             * sum(q > 0 for q in seconds)
             * (1 + int(len(modes) > 1 and any(m in ("shadow", "both") for m in modes))))
    fine = resp["fine"] and fixed is None
    pd_ = getattr(a, "palette_dither", None) or "same"
    # v2.21: one column per colour measure, Lab (unless --no-lab) and one per
    # set of RGB weights (--compare, the old test build's flag, is ignored)
    weight_sets = parse_weight_sets(getattr(a, "rgb_weights", None) or "")
    lab_on = not bool(getattr(a, "no_lab", False))
    engines = engines_for(";".join(weight_sets), lab=lab_on)
    if not engines:
        raise SystemExit("no colour measure: --no-lab needs --rgb-weights")
    compare = engines != [(True, "lab")]
    total *= len(engines)
    est = estimate_sweep_seconds(
        w, h, total, info, budgets, n_opt * len(engines), n_sec * len(engines),
        (fine_search_seconds(palettes, dithers if pd_ == "same" else [pd_], modes,
                             uniforms, seconds, len(seeds)) * len(engines) if fine else 0.0)
        + (learn_search_seconds(w, h, palettes, dithers if pd_ == "same" else [pd_],
                                modes, uniforms, len(seeds))
           * len(engines) if fixed is None else 0.0))
    all_checked = (len(palettes) == 4 and len(modes) == 4
                   and len(dithers) == len(DITHERS)
                   and len(strengths) >= len(DITHER_PRESETS))
    print(f"  budgets per view: {budgets}  (auto max {auto_max}, 75% {auto_75})")
    print(f"  samples: {total}  ·  estimate {est / 60.0:.1f} min")
    if all_checked:
        print(f"\nWARNING: every option is checked -> {total} samples "
              f"(~{est / 60.0:.1f} min rough estimate).")
    if w * h > 8_000_000 and min(budgets) < auto_max:
        raise SystemExit(
            f"tile reduction refused: {w}x{h} is {w * h / 1_000_000:.1f} MP "
            f"and the budget ({min(budgets)}) is below the auto view max "
            f"({auto_max}). A pairwise merge would be enormous. Resize or split "
            "the image, raise both budgets to the auto max, or use "
            "cap_scope=image.")

    resp.update(palettes=palettes[0], mode=modes[0], dithering=dithers[0],
                dither_strength=strengths[0], max_tiles=budgets[0])

    base_name = os.path.splitext(os.path.basename(a.source))[0]
    raw_out = os.path.normpath(a.out or os.path.join(os.getcwd(), f"sweep_{base_name}"))
    out = (raw_out if os.path.abspath(raw_out) == os.getcwd()
           else make_unique_dir(raw_out))
    setattr(a, "actual_out", out)   # the GUI reads this after cmd_sweep
    thumbs = os.path.join(out, "thumbs")
    full_dir = os.path.join(out, "full")
    os.makedirs(thumbs, exist_ok=True)
    if inp.get("regions") is not None:
        # the sweep keeps its own copy: marks changed later do not change
        # what an export of this sweep gives
        keep = os.path.join(out, "regions.json")
        if os.path.abspath(a.regions) != os.path.abspath(keep):
            shutil.copyfile(a.regions, keep)
        a.regions = os.path.abspath(keep)
    if a.full:
        os.makedirs(full_dir, exist_ok=True)

    print(f"\nsweep: {rgb.shape[1]}x{rgb.shape[0]}  gain x{gain:.2f}")
    print(f"  palettes: {palettes}")
    print(f"  dithering: {dithers}  strengths {strengths}")
    print(f"  modes: {modes}")
    if len(seeds) > 1:
        print(f"  variations: {len(seeds)} (seeds {seeds[0]} to {seeds[-1]})")
    if cweight != 1.0:
        print(f"  colour weight: {cweight * 100:.0f}% (colour against lightness, in "
              "every colour comparison of the conversion)")
    if spref != 0.5:
        print(f"  solid colour preference: {spref * 100:.0f}% (50% = normal; higher "
              "draws fewer dots)")
    if uniforms != [0.0]:
        print("  normal/shadow uniformity: "
              + ", ".join(f"{round(u * 100)}%" for u in uniforms)
              + " (shadow rows only; higher = one colour on both sides of a shadow "
              "border, less fidelity)")
    if seconds != [0.0]:
        print("  second plane: " + ", ".join(f"{round(q * 100)}%" for q in seconds)
              + " (plane A over plane B, two palettes on one tile; a typed tile cap "
              "counts both planes, an automatic one the back plane)")
        if max(palettes) < 2:
            print("  WARNING: the second plane needs 2 palettes or more: with 1 it "
                  "changes nothing")
    if resp["fine"]:
        print("  fine palette search: " + (
            "on (slower; the palettes go on colour by colour and stay only when the "
            "picture gets closer)" if fine else
            "nothing to do, the palettes come from the file"))
    if greym:
        print("  grey mode: on")
    if compare:
        print(f"  colour measures: every result {len(engines)} times - "
              + ", ".join(engine_label(e) for e in engines)
              + "; side by side in the gallery, all measured in Lab")
    if inp.get("regions") is not None:
        rt = resp["regions"]["tiles"]
        print(f"  regions: {os.path.basename(inp['regions']['path'])} "
              "(the rest of the picture follows the sweep)")
        for k_, line in enumerate(region_summary(inp["regions"]["recipes"]), 1):
            print(f"    {line} - {int((rt == k_).sum())} tiles")
    if scroll_margin():
        print("  scroll margin: on (the cap counts one more tile row and column)")
    print(f"  backdrop: #{key[0]:02X}{key[1]:02X}{key[2]:02X}  "
          f"budgets {budgets} ({cap_scope})")
    print(f"  transparent backdrop holes: {'yes' if key_holes else 'NO'} ({why})")
    if any(m in ("shadow", "both") for m in modes):
        print("  shadow borders: " + ("clean (flat dark areas ringed by bright detail "
              "go normal on one solid colour)" if resp["shadow_clean"]
              else "dotted (--shadow-dotted-edges)"))
        print("  shadow contours: " + ("kept (flat shapes with an outline are not split "
              "between normal and shadow)" if resp["shadow_contour"]
              else "free (--shadow-free-contours)"))
    pd_mode = getattr(a, "palette_dither", None) or "same"
    if fixed is not None:
        print("  palettes: FROM FILE, not optimized (index 0 of each = the backdrop)")
        for note in pal_notes:
            print(f"    {note}")
        for i, p in enumerate(fixed):
            print(f"    pal{i}: " + " ".join(f"{c[0]:02X}{c[1]:02X}{c[2]:02X}"
                                          for c in p))
    elif pd_mode == "same":
        print("  palettes: optimized with each variant's own dithering (one per "
              "palette count x dither; shadow/both get their own, shadow planned in)")
    else:
        print(f"  palettes: one optimization per palette count, with dither "
              f"{pd_mode} (shared by every dither); shadow/both get their own")

    # ---- palettes: the only expensive axis, once per palette count ----
    # shadow/both plan the shadow with the palettes (v2.4); normal and
    # highlight share the plain palettes. --shadow-late keeps the old way.
    late = bool(getattr(a, "shadow_late", False))
    groups = []
    plain = [m for m in modes if late or m not in ("shadow", "both")]
    planned = [m for m in modes if not late and m in ("shadow", "both")]
    if plain:
        groups.append((False, plain))
    if planned:
        groups.append((True, planned))
    # Palettes are optimized with the dithering they will be shown with
    # ("same", default since v2.7): an undithered palette has no colours that
    # MIX into a tone it lacks, so a dark gradient sky came out flat lilac in
    # normal and as dark shadow blocks in shadow. --palette-dither <name>
    # keeps one shared palette per count, optimized with that dither.
    # v2.14: and every seed (variations) gets its own palettes. The strength
    # is not in the key: the palettes come out the same for every strength
    # (checked), so one search serves all of them.
    def pal_key(n, plan, dith, strength, seed, uni=0.0, sec=0.0, learn=False, meas="lab"):
        return (n, plan, dith if pd_mode == "same" else pd_mode, None, seed,
                uni if plan else 0.0, sec if n > 1 else 0.0, bool(learn), meas)

    variants = []
    crop = _parse_crop(a.crop)
    if crop is not None:
        x, y, cw, ch = crop
        x = max(0, min(x, rgb.shape[1] - 1))
        y = max(0, min(y, rgb.shape[0] - 1))
        crop = (x, y, min(cw, rgb.shape[1] - x), min(ch, rgb.shape[0] - y))
    else:
        # thumbnails show the busiest view of the source (known before any
        # variant runs, so every worker crops the same place)
        crop = (info["pior_x0"] * 8, info["pior_y0"] * 8,
                (info["pior_x1"] - info["pior_x0"]) * 8,
                (info["pior_y1"] - info["pior_y0"]) * 8)

    jobs = []
    for seed in seeds:
        for n in palettes:
            for dith, strength, column, uni, sec in dither_specs:
                for vq in budgets:
                    for plan, gmodes in groups:
                        for learn, meas in engines:
                            jobs.append(dict(i=len(jobs), n=n, dith=dith,
                                             strength=strength, column=column, vq=vq,
                                             plan=plan, modes=gmodes, seed=seed,
                                             uniform=uni, second=sec,
                                             cap_auto=vq not in typed, learn=learn,
                                             measure=meas))
    keys = []
    for j in jobs:
        k_ = pal_key(j["n"], j["plan"], j["dith"], j["strength"], j["seed"], j["uniform"],
                     j["second"], j["learn"], j["measure"])
        if k_ not in keys:
            keys.append(k_)

    workers = sweep_workers(getattr(a, "workers", 0), len(jobs), rgb)
    state = dict(rgb=rgb, resp=resp, seed=a.seed, rounds=a.palette_rounds,
                 full=bool(a.full), export=bool(getattr(a, "export", False)),
                 source=a.source, out=out, thumbs=thumbs, full_dir=full_dir,
                 crop=crop, base_name=base_name, cap_scope=cap_scope,
                 view_height=view_height_px(), scroll_margin=scroll_margin(),
                 total=total, color_weight=cweight, solid_pref=spref,
                 grey_mode=greym)
    print(f"  workers: {workers} process{'es' if workers > 1 else ''} "
          f"({getattr(sweep_workers, 'why', '')}; --workers to change)")
    t_all = time.time()
    pal_cache = {}
    done = 0
    pool = None
    try:
        if workers > 1:
            pool = _start_pool(workers, state)
            run = lambda fn, items: _as_done(pool, fn, items)   # noqa: E731
        else:
            _sweep_init(state)
            run = lambda fn, items: ((it, fn(it)) for it in items)   # noqa: E731
        if fixed is not None:
            for k_ in keys:
                pal_cache[k_] = [np.asarray(p, np.uint8) for p in fixed]
        else:
            for k_, (pals, secs) in run(_sweep_palette_job, keys):
                pal_cache[k_] = pals
                n, plan, pd, pst, psd, pun, pse, pln, pme = k_
                print(f"  palettes {n}{' (shadow planned)' if plan else ''}"
                      f"{(' - ' + engine_label((pln, pme))) if compare else ''}, "
                      f"optimized with {pd}{'/' + pst if pst else ''}"
                      f"{f' seed {psd}' if len(seeds) > 1 else ''}"
                      f"{f' uniformity {round(pun * 100)}%' if pun else ''}"
                      f"{f' second plane {round(pse * 100)}%' if pse else ''}: {secs:.1f}s",
                      flush=True)
        for j in jobs:
            j["pals"] = pal_cache[pal_key(j["n"], j["plan"], j["dith"], j["strength"],
                                          j["seed"], j["uniform"], j["second"], j["learn"],
                                          j["measure"])]
        results = {}
        for j, (recs, lines) in run(_sweep_variant_job, jobs):
            results[j["i"]] = recs
            print(lines[0], flush=True)
            for rec, extra in zip(recs, lines[1:]):
                done += 1
                print(f"    [{done}/{total}] {extra}", flush=True)
                if rec.get("hl_note"):
                    print(f"        {rec['hl_note']}", flush=True)
        for i in sorted(results):
            variants.extend(results[i])
    finally:
        if pool is not None:
            pool.shutdown(wait=True, cancel_futures=True)
            _set_active_pool(None)

    dt = time.time() - t_all
    ref_path = os.path.join(out, "reference.png")
    x, y, cw, ch = crop
    Image.fromarray(rgb[y:y + ch, x:x + cw]).save(ref_path)
    Image.fromarray(rgb).save(os.path.join(out, "reference_full.png"))
    meta = {
        "source": os.path.abspath(a.source), "width": rgb.shape[1],
        "height": rgb.shape[0], "gain": gain, "key": key,
        "resize": inp["resize"], "resize_method": inp["resize_method"],
        "palette_file": palette_file_list(getattr(a, "palette_file", None)) or None,
        "fixed_palettes": ([np.asarray(p, np.uint8).tolist() for p in fixed]
                           if fixed is not None else None),
        "brightness": float(getattr(a, "brightness", 0) or 0),
        "color_weight": cweight, "solid_pref": spref, "grey_mode": greym,
        "seeds": seeds,
        "view_height": view_height_px(), "scroll_margin": scroll_margin(),
        "tool": "md_fundo_v2",
        "palettes": palettes, "dithering": dithers, "strengths": strengths,
        "dither_specs": [{"dither": d, "strength": s, "column": c, "uniform": u,
                          "second": q} for d, s, c, u, q in dither_specs],
        "uniforms": uniforms, "seconds": seconds, "fine": fine, "compare": compare,
        "rgb_weights": ";".join(weight_sets) or None, "lab": lab_on,
        "regions": (None if inp.get("regions") is None else
                    [dict(rc, tiles=int((resp["regions"]["tiles"] == k_).sum()))
                     for k_, rc in enumerate(inp["regions"]["recipes"], 1)]),
        "modes": modes, "palette_dither": a.palette_dither,
        "max_tiles": budgets, "budgets": budgets, "cap_scope": cap_scope,
        "pan": pan, "auto_max": auto_max, "auto_75": auto_75,
        "sprite": bool(resp.get("sprite")),
        "estimated_seconds": round(est, 1), "full_images": bool(a.full),
        "crop": list(crop), "seconds": round(dt, 1),
        "args": sweep_args(a), "variants": variants,
    }
    json.dump(meta, open(os.path.join(out, "sweep.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=2)
    with open(os.path.join(out, "sweep.csv"), "w", encoding="utf-8",
              newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(dict.fromkeys(k for v in variants for k in v)))
        w.writeheader()
        w.writerows(variants)
    _write_sweep_html(out, meta, rgb)
    print(f"\nsweep done: {total} variants in {dt:.1f}s")
    if compare:
        for line in compare_lines(variants, ";".join(weight_sets)):
            print(f"  {line}")
    print(f"  {os.path.join(out, 'sweep.html')}")
    print(f"  {os.path.join(out, 'sweep.json')}")
    show_link("sweep", os.path.join(out, "sweep.html"))
    return 0


# --------------------------------------------------------------------------
# export of ONE variant, after the sweep (v2.11)
# --------------------------------------------------------------------------
# --export writes the files of every variant. Usually only one is wanted, the
# one picked in the gallery, so a sweep folder can be handed back with the
# name of a variant: it is computed again from the options kept in sweep.json
# (same picture, seed, palette rounds, shadow rules) and checked pixel by
# pixel against its thumbnail and full-size preview.
ARG_KEYS = ("source", "palettes", "dithering", "modes", "dither_strength",
            "palette_dither", "palette_rounds", "max_tiles", "cap_scope",
            "view_height", "crop", "gain", "brightness", "bg_color", "no_pad",
            "pad_color", "backdrop", "backdrop_color", "seed", "shadow_dotted_edges",
            "shadow_free_contours", "shadow_late", "resize", "resize_method",
            "palette_file", "color_weight", "solid", "grey", "scroll_margin",
            "variations", "oversize", "segment", "uniform", "regions",
            "second", "fine", "compare", "rgb_weights", "no_lab")
# sweeps written before v2.11 kept no options: these are the window's
# defaults, and the contour rule did not exist yet
OLD_SWEEP_ARGS = dict(bg_color=None, no_pad=False, pad_color=None, gain="auto",
                      brightness=0.0, backdrop="border", backdrop_color=None, seed=0,
                      palette_rounds=2, palette_dither="same", shadow_late=False,
                      shadow_dotted_edges=False, shadow_free_contours=True,
                      view_height=224, cap_scope="auto", crop=None,
                      resize="none", resize_method="nearest", palette_file=None,
                      color_weight=1.0, solid=0.5, grey=False, scroll_margin=False,
                      variations=1, oversize="none", segment=None, uniform="0",
                      regions=None, second="0", fine=False, compare=False,
                      rgb_weights="", no_lab=False)


def sweep_args(a):
    out = {}
    for k in ARG_KEYS:
        v = getattr(a, k, None)
        if isinstance(v, (str, int, float, bool, type(None))):
            out[k] = v
    return out


def parse_uniforms(text, flag="--uniform"):
    """--uniform and --second: percentages, comma separated ("0", "0,50,100"); 0..100."""
    if text is None or str(text).strip() == "":
        return [0.0]
    out = []
    for item in str(text).replace(";", ",").split(","):
        item = item.strip().rstrip("%").strip()
        if not item:
            continue
        try:
            p = float(item)
        except ValueError:
            raise SystemExit(f"{flag} {text}: use percentages like 0,50,100")
        if not 0 <= p <= 100:
            raise SystemExit(f"{flag} {item}: use a value from 0 to 100")
        if p / 100.0 not in out:
            out.append(p / 100.0)
    return out or [0.0]


def compare_pairs(variants, engine=(True, "lab"), base=(False, "lab")):
    """(base, other) of every result made in both columns."""
    cur, new = {}, {}
    for v in variants:
        k = (v["palettes"], v.get("max_tiles"), v.get("column"), v["mode"], v.get("seed", 0))
        e = engine_of(v)
        if e == base:
            cur[k] = v
        elif e == engine:
            new[k] = v
    return [(cur[k], new[k]) for k in cur if k in new]


def compare_lines(variants, weights=None):
    """A few plain lines: how each column did against the first one."""
    lines = []
    perc = lambda v: v.get("de_perceived", v["de_mean"])   # noqa: E731
    order = _engine_order({"variants": variants, "rgb_weights": weights})
    for e in order[1:]:
        pairs = compare_pairs(variants, e, order[0])
        if not pairs:
            continue
        d = [perc(nv) - perc(cv) for cv, nv in pairs]
        better = sum(x < -0.005 for x in d)
        worse = sum(x > 0.005 for x in d)
        dt = [nv["tiles"] - cv["tiles"] for cv, nv in pairs]
        i, j = int(np.argmin(d)), int(np.argmax(d))
        lines += [f"{engine_label(e)} vs {engine_label(order[0])}: better in {better} of {len(d)}, worse in {worse}, "
                  f"the same in {len(d) - better - worse} (by perc, the error the eye sees "
                  "as the tool measures it; lower is better).",
                  f"  mean change {float(np.mean(d)):+.2f} perc · best {d[i]:+.2f} "
                  f"({variant_stem(pairs[i][1])})"
                  + (f" · worst {d[j]:+.2f} ({variant_stem(pairs[j][1])})"
                     if d[j] > 0.005 else "")
                  + f" · tiles {float(np.mean(dt)):+.0f} on average."]
    return lines


def variant_stem(v):
    return os.path.splitext(os.path.basename(v["thumb"]))[0]


def variant_label(v):
    n = v["palettes"]
    kb = v.get("kb_total")
    kb = f" · {kb:.1f} KB" if kb is not None else ""
    sd = f' · seed {v["seed"]}' if v.get("seed") else ""
    if "learn" in v and engine_of(v) != (True, "lab"):
        sd += " · " + engine_label(engine_of(v))
    return (f'{n} palette{"s" if n > 1 else ""} · {v["column"]} · '
            f'{v["max_tiles"]} tiles · {v["mode"]}{sd} - dE {v["de_mean"]:.2f} · '
            f'perc {v.get("de_perceived", v["de_mean"]):.2f}{kb}')


def load_sweep(folder):
    """(folder, meta) of a sweep folder or of its sweep.json."""
    folder = os.path.abspath(folder.strip().strip('"'))
    if os.path.isfile(folder):
        folder = os.path.dirname(folder)
    path = os.path.join(folder, "sweep.json")
    if not os.path.isfile(path):
        raise SystemExit(f"no sweep.json in {folder}")
    with open(path, encoding="utf-8") as f:
        return folder, json.load(f)


def export_one(folder, stem, log=print, name=None, res_dir=None):
    """Compute one variant of a sweep again and write its files.

    name: the name of the exported files (default: the source file name, plus
    the segment of a split); res_dir: where the .res and its files go
    (default: export/<variant>/res inside the sweep folder).

    Returns (export folder, identical): identical is True when the variant
    came out pixel for pixel as the sweep drew it (thumbnail and, when it
    exists, the full-size preview)."""
    folder, meta = load_sweep(folder)
    found = [v for v in meta["variants"] if variant_stem(v) == stem]
    if not found:
        raise SystemExit(f"variant not found in this sweep: {stem}")
    v = found[0]
    saved = meta.get("args")
    d = dict(OLD_SWEEP_ARGS)
    if saved:
        d.update(saved)
    else:
        log("  note: this sweep kept no options; using the window defaults")
    d["source"] = meta["source"]
    d["gain"] = meta["gain"]
    d["view_height"] = int(meta.get("view_height") or d.get("view_height") or 224)
    d["scroll_margin"] = bool(meta.get("scroll_margin", d.get("scroll_margin", False)))
    a = argparse.Namespace(**d)
    if not os.path.isfile(a.source):
        raise SystemExit(f"the source image of this sweep is gone: {a.source}")
    set_view_height(a.view_height)
    set_scroll_margin(a.scroll_margin)
    set_color_weight(getattr(a, "color_weight", 1.0))
    set_solid_pref(getattr(a, "solid", 0.5))
    set_grey_mode(getattr(a, "grey", False) or False)
    t = time.time()
    inp = _sweep_inputs(a)
    rgb, resp = inp["rgb"], inp["resp"]
    resp["cap_scope"] = meta.get("cap_scope", resp["cap_scope"])
    n, dith, strength = v["palettes"], v["dithering"], v["strength"]
    vq, mode = v["max_tiles"], v["mode"]
    seed = int(v.get("seed", a.seed))
    plan = (not a.shadow_late) and mode in ("shadow", "both")
    pd_mode = meta.get("palette_dither") or "same"
    # the sweep made the palettes of a group once, with the first strength and
    # the first budget of the run (resp.update in cmd_sweep): the same here,
    # or "clean"/"full" variants got other palettes and differed
    first = lambda k: (meta.get(k) or [None])[0]   # noqa: E731
    uni = float(v.get("uniform") or 0.0)
    sec = float(v.get("second") or 0.0)
    r = dict(resp, palettes=n, dithering=dith if pd_mode == "same" else pd_mode,
             mode="shadow" if plan else "normal",
             dither_strength=first("strengths"), max_tiles=first("budgets"),
             uniform=uni if plan else 0.0, second=sec, learn=bool(v.get("learn")))
    meas = v.get("measure") or "lab"
    if meta.get("fixed_palettes"):
        # palettes read from a file at sweep time: the same colours, even if
        # the file changed or moved since
        pals = [np.asarray(p, np.uint8) for p in meta["fixed_palettes"]]
    else:
        log(f"  {stem}: palettes...")
        set_color_space(meas)
        try:
            pals, _, _ = optimize_palettes(rgb, r, seed=seed, rounds=a.palette_rounds)
        finally:
            set_color_space("lab")
        pals = [np.asarray(p, np.uint8) for p in pals]
    r2 = dict(resp, palettes=n, dithering=dith, dither_strength=strength,
              mode="shadow" if plan else "normal", max_tiles=vq, uniform=uni,
              second=sec, cap_auto=bool(v.get("cap_auto")))
    log(f"  {stem}: tiles...")
    rr = dict(r2, mode=mode)
    set_color_space(meas)
    try:
        base = build_base(rgb, pals, r2, vq=vq, seed=seed)
        var = render_variant(rgb, base, pals, rr, mode)
    finally:
        set_color_space("lab")
    if meas != "lab":
        _remeasure(rgb, var, rr)
    # the check: what the sweep drew
    x, y, cw, ch = meta["crop"]
    x = max(0, min(x, rgb.shape[1] - 1))
    y = max(0, min(y, rgb.shape[0] - 1))
    cw = min(cw, rgb.shape[1] - x)
    ch = min(ch, rgb.shape[0] - y)
    diffs = []
    for rel, img in ((v.get("thumb"), var["rgb"][y:y + ch, x:x + cw]),
                     (v.get("full"), var["rgb"])):
        if rel and os.path.isfile(os.path.join(folder, rel)):
            ref = np.asarray(Image.open(os.path.join(folder, rel)).convert("RGB"))
            if ref.shape != img.shape:
                diffs.append(ref.shape[0] * ref.shape[1])
            else:
                diffs.append(int((ref != img).any(2).sum()))
    identical = bool(diffs) and max(diffs) == 0
    exp_dir = os.path.join(folder, "export", stem)
    base_name = os.path.splitext(os.path.basename(a.source))[0]
    seg = parse_segment(getattr(a, "segment", None))
    if seg is not None:
        base_name += f"_seg_{seg[0]}_{seg[1]}"
    res = export_variant(exp_dir, c_name((name or "").strip() or base_name), base, var,
                         pals, dict(rr, source=a.source), stem,
                         res_dir=(res_dir or "").strip() or None)
    try:
        v["export"] = os.path.relpath(os.path.dirname(res), folder).replace(os.sep, "/")
    except ValueError:          # another drive
        v["export"] = os.path.dirname(res)
    with open(os.path.join(folder, "sweep.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)
    _write_sweep_html(folder, meta, rgb)
    if identical:
        log(f"  {stem}: identical to the sweep preview ({time.time() - t:.0f}s)")
    elif diffs:
        log(f"  {stem}: WARNING - differs from the sweep preview in "
            f"{max(diffs)} pixels (the sweep was made with another version or "
            f"other options); the files match export/{stem}/1.png, not the gallery")
    log(f"  files: {exp_dir}")
    if os.path.dirname(res) != os.path.join(exp_dir, "res"):
        log(f"  .res and its files: {os.path.dirname(res)}")
    return exp_dir, identical


# --------------------------------------------------------------------------
# v2.19: a test ROM of an export, built with SGDK, to open in an emulator
# --------------------------------------------------------------------------
SGDK_PLACES = (r"C:\SGDK", r"C:\sgdk", r"C:\SGDK211", r"C:\Program Files\SGDK")
BLASTEM_PLACES = (r"C:\BlastEm\blastem.exe", r"C:\blastem\blastem.exe",
                  r"C:\Program Files\BlastEm\blastem.exe")


def is_sgdk(folder):
    return bool(folder) and all(os.path.isfile(os.path.join(folder, *p)) for p in (
        ("makefile.gen",), ("bin", "rescomp.jar"), ("bin", "make.exe" if os.name == "nt" else "")))


def find_sgdk(given=None):
    """The SGDK folder: the one given, else $GDK / $GDK_WIN, else the usual
    places. None when there is none."""
    for f in (given, os.environ.get("GDK_WIN"), os.environ.get("GDK"), *SGDK_PLACES):
        if f and is_sgdk(os.path.normpath(f)):
            return os.path.normpath(f)
    return None


def find_blastem(given=None):
    for f in (given, shutil.which("blastem"), *BLASTEM_PLACES):
        if f and os.path.isfile(f):
            return os.path.normpath(f)
    return None


def _plain_path(path):
    """A path make can use: no spaces and no accents (the 8.3 short name on
    Windows when the folder has them)."""
    if path.isascii() and " " not in path:
        return path
    if os.name == "nt":
        import ctypes
        buf = ctypes.create_unicode_buffer(1024)
        if ctypes.windll.kernel32.GetShortPathNameW(path, buf, 1024):
            short = buf.value
            if short.isascii() and " " not in short:
                return short
    return None


def _no_window():
    return {"creationflags": 0x08000000} if os.name == "nt" else {}   # CREATE_NO_WINDOW


# tiles loaded around a 320x224 view: the 41x29 it touches while it scrolls,
# plus one cell on every side, so the cells that leave and the ones that come
# in are off screen while their tiles change
STREAM_W, STREAM_H = 43, 31
STREAM_SLOTS = 0xC000 // 32 - 16    # VRAM tiles below the maps of 64x32 planes
# v2.22: one word per tile in RAM (its VRAM slot, 0 = not loaded); the count
# of cells that use a tile is kept per slot, which are few. 16000 words = 32 KB
# of the 64 KB of RAM (was 8000 tiles, two words each)
STREAM_MAX_TILES = 16000


def _tiles_of(raw):
    """Unique 8x8 drawings of indexed images (mirrors count once, as rescomp
    does) and, per layer, per cell: tile number (-1 = empty) and map attribute
    (palette, priority, flips)."""
    store, keys, layers = [], {}, []
    for im in raw:
        h, w = im.shape
        nh, nw = h // 8, w // 8
        t = im.reshape(nh, 8, nw, 8).transpose(0, 2, 1, 3).reshape(-1, 8, 8)
        idx = np.full(len(t), -1, np.int64)
        attr = np.zeros(len(t), np.int64)
        for k, tile in enumerate(t):
            col = tile & 0x0F
            pal = int(np.bincount(((tile >> 4) & 3).reshape(-1), minlength=4).argmax())
            a = (pal << 13) | (0x8000 if (tile & 0x80).any() else 0)
            if not col.any():
                attr[k] = a
                continue
            var = (col, col[:, ::-1], col[::-1, :], col[::-1, ::-1])
            key = min(v.tobytes() for v in var)
            if key not in keys:
                keys[key] = len(store)
                store.append(col.copy())
            n = keys[key]
            ref = store[n]
            for f, v in enumerate((ref, ref[:, ::-1], ref[::-1, :], ref[::-1, ::-1])):
                if np.array_equal(v, col):
                    break
            idx[k] = n
            attr[k] = a | (0x0800 if f in (1, 3) else 0) | (0x1000 if f in (2, 3) else 0)
        layers.append((idx.reshape(nh, nw), attr.reshape(nh, nw)))
    return store, layers


def _stream_peak(layers):
    """Most drawn tiles in any STREAM_W x STREAM_H window, all layers together."""
    nh, nw = layers[0][0].shape
    wh, ww = min(STREAM_H, nh), min(STREAM_W, nw)
    best = 0
    for y in range(nh - wh + 1):
        for x in range(nw - ww + 1):
            ids = np.concatenate([ly[0][y:y + wh, x:x + ww].reshape(-1) for ly in layers])
            best = max(best, int(np.unique(ids[ids >= 0]).size))
    return best


def _stream_sources(res_dir, name, shadow):
    """main.c and the .res (palettes only) of a ROM that loads the tiles as
    the camera moves: each tile gets a VRAM slot while some cell of the window
    around the view (STREAM_W x STREAM_H) uses it, and gives it back when none does."""
    raw = [np.array(Image.open(os.path.join(res_dir, f"{name}16.png")), np.uint8)]
    front = os.path.join(res_dir, f"{name}_front16.png")
    if os.path.isfile(front):
        raw.append(np.array(Image.open(front), np.uint8))
    store, layers = _tiles_of(raw)
    if len(store) > STREAM_MAX_TILES:
        raise SystemExit(f"{len(store)} different tiles: too many for the test ROM "
                         f"(at most {STREAM_MAX_TILES}). Lower the tile cap.")
    peak = _stream_peak(layers)
    if peak > STREAM_SLOTS:
        raise SystemExit(f"a scrolling view needs up to {peak} tiles at once ({STREAM_W}x"
                         f"{STREAM_H} tiles around the view), more "
                         f"than the {STREAM_SLOTS} the video memory holds. Type a tile "
                         f"cap in the Sweep about {peak - STREAM_SLOTS + 40} lower than "
                         "this variant's and export that one.")
    nh, nw = layers[0][0].shape
    pals = sorted(f for f in os.listdir(res_dir)
                  if f.startswith(f"{name}_pal") and f.endswith(".pal"))
    out = ["// test ROM of a VDP Studio export: the tiles are loaded as",
           "// the camera moves (the whole picture does not fit the video memory)",
           "#include <genesis.h>", ""]
    out += [f"extern const Palette {os.path.splitext(f)[0]};" for f in pals]
    out += ["", f"#define MAP_W {nw}", f"#define MAP_H {nh}",
            f"#define N_TILES {max(1, len(store))}", f"#define LAYERS {len(layers)}",
            f"#define SLOTS {STREAM_SLOTS}", f"#define WIN_W {min(STREAM_W, nw)}",
            f"#define WIN_H {min(STREAM_H, nh)}", ""]
    words = []
    for t in store or [np.zeros((8, 8), np.uint8)]:
        for row in t:
            v = 0
            for px in row:
                v = (v << 4) | int(px)
            words.append(f"0x{v:08X}")
    out.append("static const u32 tiles[N_TILES * 8] = {")
    out += ["    " + ",".join(words[i:i + 8]) + "," for i in range(0, len(words), 8)]
    out.append("};")
    for k, (idx, attr) in enumerate(layers):
        out.append(f"static const u16 tile_{k}[MAP_W * MAP_H] = {{")
        flat = [str(int(v) + 1) for v in idx.reshape(-1)]      # 0 = empty
        out += ["    " + ",".join(flat[i:i + 32]) + "," for i in range(0, len(flat), 32)]
        out.append("};")
        out.append(f"static const u16 attr_{k}[MAP_W * MAP_H] = {{")
        flat = [str(int(v)) for v in attr.reshape(-1)]
        out += ["    " + ",".join(flat[i:i + 32]) + "," for i in range(0, len(flat), 32)]
        out.append("};")
    out += ["static const u16 *const layer_tile[LAYERS] = {"
            + ", ".join(f"tile_{k}" for k in range(len(layers))) + "};",
            "static const u16 *const layer_attr[LAYERS] = {"
            + ", ".join(f"attr_{k}" for k in range(len(layers))) + "};",
            # one layer: plane A (B stays empty); two: back on B, front on A
            "static const VDPPlane layer_plane[LAYERS] = {"
            + ("BG_A" if len(layers) == 1 else "BG_B, BG_A") + "};", ""]
    out.append(STREAM_C.replace("@PALS@", "\n".join(
        f"    PAL_setPalette(PAL{i}, {os.path.splitext(f)[0]}.data, CPU);"
        for i, f in enumerate(pals))).replace("@SHADOW@", "TRUE" if shadow else "FALSE"))
    res = "".join(f'PALETTE {os.path.splitext(f)[0]} "{f}"\n' for f in pals)
    return "\n".join(out), res, pals, len(store), peak


STREAM_C = r"""
static u16 slot_of[N_TILES];     // VRAM tile of each tile while loaded, 0 = not
static u16 refs[SLOTS];          // cells of the window that use each slot
static u16 free_slot[SLOTS];
static u16 n_free;

static void use(u16 x, u16 y, s16 delta)
{
    u16 c = y * MAP_W + x;
    for (u16 k = 0; k < LAYERS; k++)
    {
        u16 t = layer_tile[k][c];
        u16 e = layer_attr[k][c];
        if (t)
        {
            t--;
            u16 s = slot_of[t];
            if (delta > 0)
            {
                if (s == 0)
                {
                    s = free_slot[--n_free];
                    slot_of[t] = s;
                    VDP_loadTileData(tiles + t * 8, s, 1, CPU);
                }
                refs[s - TILE_USER_INDEX]++;
                e |= s;
            }
            else if (--refs[s - TILE_USER_INDEX] == 0)
            {
                free_slot[n_free++] = s;
                slot_of[t] = 0;
            }
        }
        // an empty cell shows tile 0 (all index 0), with its own priority
        if (delta > 0)
            VDP_setTileMapXY(layer_plane[k], e, x & 63, y & 31);
    }
}

static s16 wx = -1000, wy = -1000;   // top left cell of the loaded window

// the cells of window a that are not in window b (row by row: cheap)
static void minus(s16 ax, s16 ay, s16 bx, s16 by, s16 delta)
{
    for (s16 y = ay; y < ay + WIN_H; y++)
    {
        if (y < by || y >= by + WIN_H)
        {
            for (s16 x = ax; x < ax + WIN_W; x++)
                use(x, y, delta);
            continue;
        }
        for (s16 x = ax; x < ax + WIN_W && x < bx; x++)
            use(x, y, delta);
        for (s16 x = (bx + WIN_W > ax ? bx + WIN_W : ax); x < ax + WIN_W; x++)
            use(x, y, delta);
    }
}

static void move_window(s16 nx, s16 ny)
{
    if (nx > MAP_W - WIN_W) nx = MAP_W - WIN_W;
    if (ny > MAP_H - WIN_H) ny = MAP_H - WIN_H;
    if (nx < 0) nx = 0;
    if (ny < 0) ny = 0;
    if (nx == wx && ny == wy)
        return;
    // first give back the cells that leave, then load the ones that come in
    if (wx >= 0)
        minus(wx, wy, nx, ny, -1);
    minus(nx, ny, wx, wy, +1);
    wx = nx;
    wy = ny;
}

int main(bool hardReset)
{
    s16 sx = 0, sy = 0;
    const s16 max_sx = MAP_W * 8 > 320 ? MAP_W * 8 - 320 : 0;
    const s16 max_sy = MAP_H * 8 > 224 ? MAP_H * 8 - 224 : 0;
    u16 joy;

    VDP_setScreenWidth320();
    VDP_setScreenHeight224();
    VDP_setWindowOff();
    VDP_setBackgroundColor(0);
    VDP_setPlaneSize(64, 32, TRUE);
    VDP_clearPlane(BG_A, TRUE);
    VDP_clearPlane(BG_B, TRUE);
    // tile 0 is blank: every palette has the backdrop at index 0
    VDP_fillTileData(0, 0, 1, TRUE);
    for (u16 i = 0; i < SLOTS; i++)
        free_slot[i] = TILE_USER_INDEX + SLOTS - 1 - i;
    n_free = SLOTS;
@PALS@
    VDP_setHilightShadow(@SHADOW@);
    move_window(-1, -1);

    while (TRUE)
    {
        joy = JOY_readJoypad(JOY_1);
        if (joy & BUTTON_LEFT)  sx -= 2;
        if (joy & BUTTON_RIGHT) sx += 2;
        if (joy & BUTTON_UP)    sy -= 2;
        if (joy & BUTTON_DOWN)  sy += 2;
        if (sx < 0)      sx = 0;
        if (sx > max_sx) sx = max_sx;
        if (sy < 0)      sy = 0;
        if (sy > max_sy) sy = max_sy;

        SYS_doVBlankProcess();
        // in the blank: the new scroll first (the column that leaves is then
        // off screen), then the cells that come in, still off screen
        VDP_setHorizontalScroll(BG_A, -sx);
        VDP_setVerticalScroll(BG_A, sy);
        VDP_setHorizontalScroll(BG_B, -sx);
        VDP_setVerticalScroll(BG_B, sy);
        move_window((sx >> 3) - 1, (sy >> 3) - 1);
    }
    return 0;
}
"""


def build_rom(exp_dir, res_dir=None, sgdk=None, log=print):
    """Build a ROM that shows an export, as the C code of its report.md does
    (the pad pans a picture bigger than the screen). Returns the .bin path.

    exp_dir: the export folder (export/<variant>, where report.md is);
    res_dir: where its .res went, when not exp_dir/res. The ROM is written to
    exp_dir/rom/<name>.bin; when the build fails, exp_dir/rom/build.log says
    why."""
    import re
    import tempfile
    rep_path = os.path.join(exp_dir, "report.md")
    if not os.path.isfile(rep_path):
        raise SystemExit(f"no report.md in {exp_dir}: export the variant first")
    report = open(rep_path, encoding="utf-8").read()
    m = re.search(r"```c\n(.*?)```", report, re.S)
    names = re.findall(r"extern const Image (\w+);", m.group(1) if m else "")
    if not m or not names:
        raise SystemExit("the report of this export has no C code to build")
    name = names[0]
    res_dir = res_dir or os.path.join(exp_dir, "res")
    # the code of the report loads the whole picture at once; when its tiles do
    # not fit the video memory (or the picture is over one plane), the test ROM
    # loads them as the camera moves instead
    stream = None
    if os.path.isfile(os.path.join(res_dir, f"{name}16.png")):
        raw = [np.array(Image.open(os.path.join(res_dir, f"{name}16.png")), np.uint8)]
        fp = os.path.join(res_dir, f"{name}_front16.png")
        if os.path.isfile(fp):
            raw.append(np.array(Image.open(fp), np.uint8))
        whole = 0
        for r in raw:          # as rescomp counts: the blank tile too, when used
            store, ly = _tiles_of([r])
            whole += len(store) + int((ly[0][0] < 0).any())
        h, w = raw[0].shape
        if whole > tile_room(w, h) or w > 512 or h > 512:
            log(f"  the whole picture has about {whole} tiles, more than the "
                f"{tile_room(w, h)} the video memory holds at once: the test ROM "
                "loads them as the camera moves")
            stream = _stream_sources(res_dir, name, "VDP_setHilightShadow(TRUE)" in report)
            log(f"  {stream[3]} different tiles; at most {stream[4]} loaded at once")
    files = [f"{name}.res", f"{name}16.png"] + [
        f for f in sorted(os.listdir(res_dir))
        if f.startswith(f"{name}_pal") and f.endswith(".pal")
        or f == f"{name}_front16.png"]
    for f in files[:2]:
        if not os.path.isfile(os.path.join(res_dir, f)):
            raise SystemExit(f"{f} is missing in {res_dir}: export the variant again")
    gdk = find_sgdk(sgdk)
    if gdk is None:
        raise SystemExit("SGDK not found. Install it (github.com/Stephane-D/SGDK) "
                         "and pick its folder.")
    gdk_plain = _plain_path(gdk)
    if gdk_plain is None:
        raise SystemExit(f"the SGDK folder has spaces or accents in its path: {gdk}. "
                         "Move it to a plain folder such as C:\\SGDK.")
    if shutil.which("java") is None:
        raise SystemExit("Java not found: SGDK needs it to read the .res. Install a "
                         "Java runtime (Adoptium or Microsoft OpenJDK) and try again.")
    out_dir = os.path.join(exp_dir, "rom")
    os.makedirs(out_dir, exist_ok=True)
    work = tempfile.mkdtemp(prefix="md_bg_rom_")
    try:
        plain = _plain_path(work)
        if plain is None:
            raise SystemExit(f"no plain temporary folder for make: {work}")
        os.makedirs(os.path.join(plain, "res"))
        os.makedirs(os.path.join(plain, "src"))
        if stream is None:
            for f in files:
                shutil.copyfile(os.path.join(res_dir, f), os.path.join(plain, "res", f))
            code = ("// test ROM of a VDP Studio export (report.md)\n"
                    "#include <genesis.h>\n\n" + m.group(1))
        else:
            for f in stream[2]:
                shutil.copyfile(os.path.join(res_dir, f), os.path.join(plain, "res", f))
            with open(os.path.join(plain, "res", "pals.res"), "w", encoding="ascii",
                      newline="\n") as fh:
                fh.write(stream[1])
            code = stream[0]
        with open(os.path.join(plain, "src", "main.c"), "w", encoding="ascii",
                  errors="replace", newline="\n") as fh:
            fh.write(code)
        env = dict(os.environ)
        env.update(GDK=gdk_plain.replace("\\", "/"), GDK_WIN=gdk_plain)
        env["PATH"] = os.path.join(gdk_plain, "bin") + os.pathsep + env.get("PATH", "")
        log(f"  building the ROM with SGDK ({gdk})...")
        t = time.time()
        try:
            r = subprocess.run([os.path.join(gdk_plain, "bin", "make"), "-f",
                                os.path.join(gdk_plain, "makefile.gen")],
                               cwd=plain, env=env, capture_output=True, text=True,
                               errors="replace", timeout=600, **_no_window())
        except subprocess.TimeoutExpired:
            raise SystemExit("the ROM build took over 10 minutes and was stopped")
        rom = os.path.join(plain, "out", "rom.bin")
        logf = os.path.join(out_dir, "build.log")
        if r.returncode != 0 or not os.path.isfile(rom):
            with open(logf, "w", encoding="utf-8") as fh:
                fh.write(r.stdout + "\n" + r.stderr)
            tail = "\n".join((r.stderr or r.stdout).strip().splitlines()[-6:])
            raise SystemExit(f"SGDK could not build the ROM (details in {logf}):\n{tail}")
        dst = os.path.join(out_dir, f"{name}.bin")
        shutil.copyfile(rom, dst)
        shutil.copyfile(os.path.join(plain, "src", "main.c"),
                        os.path.join(out_dir, "main.c"))
        if os.path.isfile(logf):
            os.remove(logf)
        log(f"  ROM: {dst} ({os.path.getsize(dst) // 1024} KB, {time.time() - t:.0f}s)")
        return dst
    finally:
        shutil.rmtree(work, ignore_errors=True)


def open_in_emulator(rom, blastem=None):
    """Start BlastEm with the ROM (it runs on its own)."""
    exe = find_blastem(blastem)
    if exe is None:
        raise SystemExit("BlastEm not found: pick blastem.exe (www.retrodev.com/blastem)")
    subprocess.Popen([exe, rom], cwd=os.path.dirname(exe), close_fds=True)
    return exe


def cmd_export(a):
    folder, meta = load_sweep(a.sweep)
    stems = [variant_stem(v) for v in meta["variants"]]
    if not a.variant:
        print(f"variants of {folder}:")
        for i, v in enumerate(meta["variants"], 1):
            print(f"  {i:3d}  {variant_stem(v)}   ({variant_label(v)})")
        print("")
        print("export one with --variant <name or number>")
        return 0
    picked = []
    for item in a.variant.split(","):
        item = item.strip()
        if item.isdigit() and 1 <= int(item) <= len(stems):
            item = stems[int(item) - 1]
        picked.append(item)
    ok = True
    for stem in picked:
        exp_dir, same = export_one(folder, stem, name=getattr(a, "name", None),
                                   res_dir=getattr(a, "res", None))
        ok = ok and same
        if getattr(a, "rom", False) or getattr(a, "blastem", None):
            rom = build_rom(exp_dir, getattr(a, "res", None), getattr(a, "sgdk", None))
            if getattr(a, "blastem", None):
                exe = open_in_emulator(rom, None if a.blastem == "auto" else a.blastem)
                print(f"  opened in {exe}")
    return 0 if ok else 2


def _export_interactive(folder):
    """Double-clicked console, a sweep folder given: pick variants by number."""
    folder, meta = load_sweep(folder)
    stems = [variant_stem(v) for v in meta["variants"]]
    print("")
    print(f"sweep: {folder}")
    for i, v in enumerate(meta["variants"], 1):
        print(f"  {i:3d}  {variant_label(v)}")
    print("")
    try:
        ans = input("export which? number(s), comma separated (Enter = none): ").strip()
    except EOFError:
        ans = ""
    for item in [t.strip() for t in ans.split(",") if t.strip()]:
        if not item.isdigit() or not 1 <= int(item) <= len(stems):
            print(f"  not a number from the list: {item}")
            continue
        export_one(folder, stems[int(item) - 1])
    return 0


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
        p.add_argument("--resize", help="width, height, none, 400x, x300 or 400x300")
        p.add_argument("--resize-method", choices=RESIZE_METHODS)
        p.add_argument("--color-weight", type=float,
                       help="colour weight vs lightness, 0..1 (default 1 = normal; "
                            "0 = lightness only)")
        p.add_argument("--solid", type=float,
                       help="dots vs solid colour, 0..1 (default 0.5 = normal; "
                            "higher draws fewer dots, lower dithers more)")
        p.add_argument("--uniform", type=float,
                       help="normal/shadow uniformity, 0..1 (default 0 = off)")
        p.add_argument("--grey", choices=("on", "off"),
                       help="grey mode: measure only the grey a monochrome filter "
                            "shows (BlastEm levels, Rec.601)")
        p.add_argument("--bg-color", help="RRGGBB behind the alpha channel (default FFFFFF)")
        p.add_argument("--oversize", choices=("split", "resize", "none"),
                       help="what to do when a side is over the 512 px plane limit")
        p.add_argument("--max-tiles", type=int,
                       help="cap the unique tiles of every sample (0 = no limit)")
        p.add_argument("--view-height", type=int, choices=(224, 240), default=224)
        p.add_argument("--scroll-margin", choices=("on", "off"))
        p.add_argument("--cap-scope", choices=("image", "view"),
                       help="does the tile cap apply to the whole image"
                            " or to each 320x240 view")
        p.set_defaults(func=fn, cmd=name)

    c = sub.add_parser("choose", aliases=["escolher"])
    c.add_argument("choice", help="1..4 or A..D")
    c.add_argument("--samples", required=True)
    c.set_defaults(func=cmd_choose)

    s = sub.add_parser("sweep", aliases=["grade"],
                       help="comparison grid of palettes x dither x mode")
    s.add_argument("--source", required=True)
    s.add_argument("--out")
    s.add_argument("--palettes", default="1,2,3,4")
    s.add_argument("--dithering", default="none,ordered4,ordered8,floyd")
    s.add_argument("--modes", default="normal,shadow,highlight,both")
    s.add_argument("--dither-strength", default="25,50,75",
                   help="comma list of percentages, 0 to 100: 0 = no dots, 50 = medium, 100 = most dots "
                        "(ignored by none)")
    s.add_argument("--palette-dither", default="same", choices=("same",) + tuple(DITHERS),
                   help="dithering used to optimize the palettes: 'same' (default) "
                        "= each variant's own dithering; a name = one shared palette "
                        "per count optimized with it (faster)")
    s.add_argument("--palette-rounds", type=int, default=2,
                   help="refinement rounds of the cached palette (1-3; default 2)")
    s.add_argument("--max-tiles", default="",
                   help="one or two per-view budgets, comma separated; blank = "
                        "auto max view and 75%% of it; max = the auto max view alone")
    s.add_argument("--cap-scope", choices=("auto", "image", "view"), default="auto",
                   help="auto: view for pan backgrounds, image for static")
    s.add_argument("--view-height", type=int, choices=(224, 240), default=224,
                   help="one view for the per-view cap: 224 NTSC, 240 PAL")
    s.add_argument("--scroll-margin", action="store_true",
                   help="the per-view tile cap counts one more tile row and "
                        "column: the ones a pixel-by-pixel scroll shows")
    s.add_argument("--crop", help="thumbnail crop x,y,w,h (default: peak view)")
    s.add_argument("--full", action="store_true",
                   help="also write full-size RGB previews for every variant")
    s.add_argument("--resize", default="none",
                   help="resize the source first: none, 400x (width 400, aspect kept),"
                        " x300 (height 300, aspect kept), 400x300 (both sides),"
                        " width (=320x) or height (=x224)")
    s.add_argument("--resize-method", choices=RESIZE_METHODS, default="nearest",
                   help="nearest (default, adds no colour) or an interpolation")
    s.add_argument("--palette-file",
                   help="fixed palettes from a file (.pal or .png) instead of "
                        "optimizing them; several files separated by ';'. Every "
                        "16 colours make one palette (colour 0 = backdrop slot); "
                        "the palette count comes from the file")
    s.add_argument("--gain", default="auto",
                   help="brightness gain: auto (default), none (=1.0) or a number "
                        "like 1.2")
    s.add_argument("--color-weight", type=float, default=1.0,
                   help="weight of the colour against the lightness in every "
                        "colour comparison of the conversion: 1 (default, normal) "
                        "down to 0 (lightness only). Lower lets slightly tinted "
                        "colours of the right lightness in")
    s.add_argument("--solid", type=float, default=0.5,
                   help="dots vs solid colour, 0..1 (default 0.5 = normal; higher "
                        "draws fewer dots, lower dithers more)")
    s.add_argument("--uniform", default="0",
                   help="normal/shadow uniformity in %%, one column each: 0 "
                        "(default, off) or a list like 0,50,100. Higher: one colour "
                        "on both sides of a shadow border, less fidelity")
    s.add_argument("--second", default="0",
                   help="second plane in %%, one column each: 0 (default, off) or a "
                        "list like 0,50. Plane A goes over plane B, so one tile can "
                        "show two palettes (30 colours); higher uses it on more "
                        "tiles. Needs 2 palettes or more")
    s.add_argument("--fine", action="store_true",
                   help="fine palette search: go on from the usual palettes, moving "
                        "colours between them one by one (slower)")
    s.add_argument("--compare", action="store_true", help=argparse.SUPPRESS)
    s.add_argument("--rgb-weights", default="",
                   help="one more column per set of RGB weights (red-green-blue, a "
                        "list: '2-4-1; 3-6-1'): colours measured as sRGB with those "
                        "weights instead of Lab. Only the ratio counts. Empty "
                        "(default) = Lab only")
    s.add_argument("--no-lab", action="store_true",
                   help="no Lab column: only the RGB weights given")
    s.add_argument("--regions",
                   help="regions file made in the Regions window (<image>.regions."
                        "json): the marked parts of the picture are converted with "
                        "their own dither, dots and shadow rule; the rest follows "
                        "the sweep")
    s.add_argument("--oversize", choices=OVERSIZE, default="none",
                   help="over the 512 px plane: none (keep, the ROM handles it), "
                        "resize (shrink to fit) or split (one sweep per segment)")
    s.add_argument("--segment", help=argparse.SUPPRESS)
    s.add_argument("--grey", action="store_true",
                   help="grey mode: every colour counts only as the grey a "
                        "monochrome filter shows (the MD levels as BlastEm "
                        "outputs them, Rec.601). Any colour of the right grey "
                        "will do: view the result through the filter.")
    s.add_argument("--brightness", type=float, default=0.0)
    s.add_argument("--bg-color")
    s.add_argument("--no-pad", action="store_true")
    s.add_argument("--pad-color")
    s.add_argument("--backdrop", choices=("border", "color"), default="border")
    s.add_argument("--backdrop-color")
    s.add_argument("--seed", type=int, default=0)
    s.add_argument("--variations", type=int, default=1,
                   help="run every combination this many times, with seed, "
                        "seed + 1, ... (1 = once; up to 50)")
    s.add_argument("--workers", type=int, default=0,
                   help="worker processes (0 = auto: cores - 1, limited by free memory)")
    s.add_argument("--export", action="store_true",
                   help="also write the palette (.pal), map (JSON), indexed PNG, "
                        ".res and report for every variant, in export/<variant>/")
    s.add_argument("--shadow-dotted-edges", action="store_true",
                   help="keep the shadow in flat dark regions ringed by bright "
                        "detail (a dotted halo on their border); by "
                        "default they go normal on one solid colour")
    s.add_argument("--shadow-free-contours", action="store_true",
                   help="let each tile of a flat shape with a sharp outline (a door) "
                        "pick normal or shadow on its own; by default the "
                        "shape takes one state, dark ones shadow - contour before colour")
    s.add_argument("--shadow-late", action="store_true",
                   help="decide the shadow per finished tile, after the "
                        "palettes, dither and reduction (default: plan it "
                        "with the palettes)")
    s.set_defaults(func=cmd_sweep, cmd="sweep")

    e = sub.add_parser("export", aliases=["exportar"],
                       help="write the palette, map and .res of ONE variant of a sweep")
    e.add_argument("--sweep", required=True, help="the sweep folder (or its sweep.json)")
    e.add_argument("--variant", help="variant name as shown under each picture in "
                   "sweep.html (or its number); comma list for several; "
                   "blank = list them")
    e.add_argument("--name", help="name of the exported files (default: the source "
                   "file name)")
    e.add_argument("--res", help="folder for the .res, palettes, map and indexed PNG "
                   "(default: export/<variant>/res inside the sweep folder)")
    e.add_argument("--rom", action="store_true",
                   help="also build a test ROM with SGDK (export/<variant>/rom/"
                        "<name>.bin): the C code of the report, the pad pans")
    e.add_argument("--sgdk", help="the SGDK folder (default: $GDK, else C:\\SGDK)")
    e.add_argument("--blastem", nargs="?", const="auto",
                   help="build the ROM and open it in BlastEm (optional: the path of "
                        "blastem.exe; default C:\\BlastEm)")
    e.set_defaults(func=cmd_export, cmd="export")

    sub.add_parser("selftest").set_defaults(func=lambda a: selftest())

    try:
        # an image dragged onto the exe arrives as the only argument
        handoff = not os.environ.get("MD_TOOLS_NO_HANDOFF")
        if (handoff and getattr(sys, "frozen", False) and len(sys.argv) == 2
                and os.path.isfile(sys.argv[1])):
            gui = os.path.join(os.path.dirname(sys.executable),
                               "md_fundo_sweep_gui_v2.exe")
            if os.path.isfile(gui):
                subprocess.Popen([gui, sys.argv[1]])
                return 0
            a = ap.parse_args(["sweep", "--source", sys.argv[1]])
            rc = a.func(a)
            _pausa()
            return rc

        if getattr(sys, "frozen", False) and len(sys.argv) == 1:
            gui = os.path.join(os.path.dirname(sys.executable),
                               "md_fundo_sweep_gui_v2.exe")
            if handoff and os.path.isfile(gui):
                subprocess.Popen([gui])
                return 0
            # double click without the GUI: ask for the image
            print("md_fundo - Mega Drive background tool")
            print("")
            print("type the path of the image (drag it into this window),")
            print("or of a sweep folder to export one of its variants,")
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
            if (os.path.isdir(caminho) or
                    os.path.basename(caminho).lower() == "sweep.json"):
                rc = _export_interactive(caminho)
                _pausa()
                return rc
            a = ap.parse_args(["sweep", "--source", caminho])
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
    import multiprocessing
    multiprocessing.freeze_support()
    sys.exit(main())
