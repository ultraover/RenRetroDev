# VDP Studio

*by RenRetroDev*

Convert any picture into a **Sega Mega Drive / Genesis background**: palettes on the
real 512-colour grid, 8×8 tiles with mirror deduplication, a tile budget per
screen, dithering, VDP shadow, and ready-to-use files for
[SGDK](https://github.com/Stephane-D/SGDK) (`.res`, `.pal`, indexed PNG, map JSON
and sample C code).

![Original and four conversions](docs/example_sheet.png)

*Original photo, then: 1 palette without dithering · 2 palettes with Floyd-Steinberg ·
4 palettes with Floyd-Steinberg and VDP shadow · 4 palettes with Riemersma and a
budget of 400 unique tiles per screen.*

It also converts the frames of a **character** into an SGDK sprite sheet, and
edits the **tiles** of what it exports. One program, four tools:

![Start screen](docs/screen_start.png)

| Tool | What it is for |
|---|---|
| **[Background](#background)** | Convert one image: try many combinations at once (palettes × dithering × modes × tile budgets), compare them all and export the one you like. This is the **Sweep**. |
| **[Regions](#regions)** | Mark parts of a picture (the sky, the ground, a building) and give each one its own dither, dots, shadow and second plane rule. The Sweep converts them that way; the rest of the picture follows the sweep. |
| **[Sprite](#sprite-converter)** | Convert the frames of a character in one go: one shared palette, every dither compared **animated**, and an SGDK sprite sheet (`.png`, `.pal`, `.res`). |
| **[Tile editor](#tile-editor)** | Open an export and rearrange its 8×8 tiles: copy, paste, delete, mirror, and turn each tile's priority on or off. See where each tile is used, edit its pixels, switch its palette, and see and replace the colours of the palettes. |

Background and Sprite also run from the [command line](#command-line), for
scripts and batch work.

## Quick start (Windows)

1. Download `VDP_Studio.exe` from the [release page](https://github.com/ultraover/RenRetroDev/releases/tag/VDP-Studio-v3.0).
2. Double-click it and pick **Background**.
3. Drop an image on the window, pick the palettes and the looks to try, and
   press **Generate**.
4. Click the result you like (double click to see it full size), give it a
   name and your project's `res` folder, and press **Export this one**, or
   **Test ROM in BlastEm** to see it running.

No installation is needed. The program keeps its settings (`profile.json`), the
default `res/` export folder and any error log in
`Documents\VDP Studio`.

> **Antivirus warning.** Single-file Python programs are sometimes flagged by
> mistake. The full source is in `src/`, and `SHA256SUMS.txt` lists the hash of
> the released `.exe` so you can check that your download is the published one.

## Background

![Background window, Basic mode](docs/screen_sweep.png)

**Basic** asks only for what changes the picture most: how many palettes, the
look (Flat, Smooth dots, Pattern, Grid), the amount of dots, the tile limit,
and whether to try shadow and highlight too. Every palette count makes one row
of results and every look one column. **Advanced** has every control described
below, in parts that open and close; when you go back to Basic, a strip lists
the Advanced settings still in use and a button puts them back.

![Background window, Advanced mode](docs/screen_sweep_advanced.png)

### What it does

- **Palettes:** 1 to 4 palettes of 15 colours plus a shared backdrop (index 0),
  chosen on the MD 8-level grid: k-means first, then the tool swaps the colours
  that are left over for what errs most and fits the colours to the dots. Every
  8×8 tile picks the palette that draws it best. You can also start from your own palette file.
- **Tiles:** identical and mirrored (H, V, HV) tiles count once. The tile budget
  applies to the **whole image** or to **every 320×224 (NTSC) / 320×240 (PAL)
  view** of a scrolling background. The per-view check slides one tile at a
  time, so every camera position fits. Over-budget tiles are merged into the
  closest real tile, judged in the palette of the position that changes.
  **Scroll margin** (Sweep and Tile editor): a game that scrolls
  pixel by pixel shows, between two tile steps, part of one more tile column
  and row (41 × 29 tiles in NTSC, 41 × 31 in PAL), and all of them must be in
  VRAM at once. With the margin on, the per-view cap counts those windows (on
  an axis no longer than the view, nothing changes: a 320 px wide image gets
  only the extra row). Command line: `--scroll-margin`.
- **Dithering:** `none`, `ordered2`, `ordered4`, `ordered8`, `floyd`,
  `atkinson`, `stucki`, `halftone`, `bluenoise`, `riemersma` and the pattern
  dithers `diagonal4`, `horizontal4`, `vertical4`, `diagonal2`, `horizontal2`,
  `vertical2` (each pixel picks 4 or 2 colours that mix to it and they fill a
  2×2 cell; the vertical ones blend on composite video). Each one has
  a strength from 0 to 100% (0 = no dots, 50 = medium, 100 = most dots). The
  palette is optimized with the
  dithering it will be shown with.
- **`ordered2` (Bayer 2×2, 2N−1 tones):** the colours of the palette are put
  in order of lightness and each one mixes only with its neighbour, always
  half and half, as a fine checkerboard. So N colours give 2N−1 tones: the N
  colours plus one in-between tone for each pair of neighbours, with no 25% or
  75% mixes and no far colours mixed. It is made for palettes that climb in
  lightness (a ladder palette, grey mode). The strength sets how much closer
  the checker must come than the solid colour (at 75% it is used whenever it
  is closer, at 25% it must be 2 ΔE closer). In the Sweep it starts unticked.
- **Shadow (VDP shadow/highlight mode):** a low-priority tile is shown at half
  brightness, which costs no colours. In `shadow` mode the tool plans the
  shadow together with the palettes, so the 15 colours can leave the darks to
  the shadow. It avoids an 8×8 mosaic on smooth areas and counts the darkened
  backdrop. The shadow is written into the map (the tile priority bit).
  In your game, that priority bit also decides what is drawn in front: the
  normal tiles are high priority, so give your sprites high priority too; the
  shadow only shows where both planes are low priority; and on sprites, PAL3
  colours 14 and 15 become highlight and shadow operators instead of colours.
  `report.md` explains it next to the export.
  A flat dark area ringed by bright detail (a pit next to rock) goes normal
  on one solid colour, so its border shows no dotted halo. The Sweep window has a
  checkbox for it; on the command line, `--shadow-dotted-edges` keeps the
  shadow there, with a dotted border.
  A flat shape with a sharp outline (a door in a dark wall) is never split
  between normal and shadow tiles, so its outline stays; dark shapes go
  shadow even when the colour is a little less exact (contour before colour).
  The Sweep window has a "keep contours" checkbox; on the command line,
  `--shadow-free-contours` lets each tile pick on its own again.
- **Highlight:** on a plane, highlight needs sprites (PAL3 colour 14), so the tool
  only **measures** it. It reports how much it would help and how many sprites
  it would take against the VDP limits (80 per screen, 20 and 320 px per line),
  and shows a preview.
- **Resize:** the Sweep can resize the picture before the conversion. Type
  only the width or only the height and keep the aspect ratio, or untick it
  and give both sides. Pick the method: `nearest` (the default, sharp, adds no
  colour, right for pixel art), `bilinear`, `bicubic`, `lanczos` or `area`
  (smoother, best to shrink a photo or a painting, but they add in-between
  colours the palette has to absorb). On the command line: `--resize 400x`
  (width 400), `--resize x300` (height 300), `--resize 400x300` (both) and
  `--resize-method lanczos`.
- **Palette file in the Sweep:** give a `.pal` (JASC-PAL or plain `R G B`
  lines) or a `.png` (indexed, or a strip of colours) and the Sweep uses those
  colours instead of making its own palettes. Every 16 colours make one
  palette, up to 4 (64 colours); in a block of 16, colour 0 is the backdrop
  slot and the Sweep's backdrop goes there. A file with 15 colours or fewer has
  only colours. Several files, one palette each: separate them with `;`. The
  palette count then comes from the file. Command line: `--palette-file`.
- **Brightness gain in the Sweep:** "auto" (the default) brightens the picture
  until its brightest pixels reach about 230, and never darkens it; the window
  shows what auto would use for the loaded image. Untick it to type the gain
  (1.00 = no change), and add a brightness offset if needed. Command line:
  `--gain none`, `--gain 1.2`, `--brightness -10`.
- **Colour measure:** how the tool tells which colour is closer. **Lab** is the
  usual one. **RGB weights** measures in sRGB with the red-green-blue weights
  you type, such as `2-4-1`; only the ratio counts, and a list
  (`2-4-1; 3-6-1`) makes one column each, next to Lab if it is ticked. No
  measure wins on every picture, so compare. Command line:
  `--rgb-weights "2-4-1; 3-6-1"`, `--no-lab`.
- **Colour weight:** how much a difference of colour
  counts against a difference of lightness, in every colour comparison of the
  conversion (the colour of each pixel, the palette of each tile, the palettes
  made). 100% is normal; 0% counts only the lightness. Lower, a slightly
  tinted colour of the right lightness can win over a grey of the wrong one;
  the colour error left over still goes to the neighbours, so they lean to
  the opposite tint and the mix stays neutral. The result: smoother tones and
  fewer dots, with a little tint. On a grey picture it needs a palette with
  near-greys (a palette file; pairs of opposite tints work best). 40% is a
  good start. Command line: `--color-weight 0.4`.
- **Grey mode:** for a game seen through a monochrome
  filter. Every colour counts only as the grey the filter shows: the MD levels
  as BlastEm outputs them (0, 49, 87, 119, 146, 174, 206, 255, and its shadow
  and highlight steps), weighted by Rec.601 (0.299 R + 0.587 G + 0.114 B). Any
  colour of the right grey will do, so the picture looks odd in colour and
  right through the filter. The palettes it makes pick, from all 512
  colours, the greys the picture needs: a grey cave went from 4 greys to 39.
  A palette file that climbs in grey (60 colours, one grey each) works too.
  Command line: `--grey`.
- **Solid vs dots (Sweep):** a preference between dots and solid colour for
  every dither, ordered and diffusion. 50% is neutral. Higher, a dither must win by more before it draws dots and the
  diffusions spread less error: smoother and flatter. Lower, it dithers more
  readily: more tones, more grain. The palette of each tile follows the same
  preference. Command line: `--solid 0.7`.
- **Normal/shadow uniformity (Sweep):** with shadow, one piece of the drawing
  that crosses normal and shadow tiles comes out in two colours, one on each
  side (a normal tile shows the even DAC steps, a shadow tile the steps 0 to
  7). Higher gives up some fidelity for one colour on both sides: every source
  colour shown in both states takes the colour of the state that shows most of
  it, the tiles move whole to that state when they can, and the palettes are
  fitted to it. 0% is off. Type one value or a list in %
  (`0, 50, 100`): one column each, and only the shadow rows change. Every card
  shows the **normal/shadow jump**: dE between the two sides of one source
  colour, and how much of the picture sits on the smaller side. Command line:
  `--uniform 0,50,100`.
- **Fine palette search (Sweep):** a checkbox, off by default. After the usual
  palettes, the tool goes on trying: it moves one colour between palettes, or
  drops one for another of the picture, hundreds of times, and keeps what brings
  the picture closer. With dots it also tries stronger colours, which dots mix
  better. The usual palettes stay when nothing is better. It takes about 10
  seconds to 2 minutes more for each set of palettes, not more tiles. It looks at
  the whole picture: large areas gain, and a small spot of a rare colour may lose
  it, so compare with a sweep without it. The second plane always uses its own
  fine search; a palette file is never changed. Command line: `--fine`.
- **Second plane (Sweep):** two palettes on one tile. A tile can only use one
  palette, so a leaf in front of water has to choose. With the second plane the
  picture goes out as **two images**: `name` for plane B, a complete picture,
  and `name_front` for plane A, which draws over it only the pixels another
  palette does better. 0% is off; higher uses plane A on more
  tiles; 50% is a good start. Type one value or a list in % (`0, 50`): one
  column each. Needs 2 palettes or more, works with every dither and with
  shadow, and takes longer (a finer palette search). The cost:
  - **More tiles.** Each card tells how many each plane takes. A typed tile cap
    counts the two planes; with an automatic cap the front plane takes what the
    video memory still holds (1520 tiles in all; 1328 with a 64×64 plane). Leave
    room for sprites and font: type a cap. With a tight cap there is little left
    for plane A and the result can look worse than one plane, so keep a 0 column
    to compare.
  - **No parallax:** both planes are taken and must scroll together.

  Command line: `--second 0,50`.
- **Backdrop:** the border colour becomes the transparent backdrop only when the
  file has transparency, or when almost all of the border is that colour. A sky
  or a gradient at the edge stays part of the art. Or pick a **fixed colour**
  ("Backdrop (index 0)" in the Sweep, `--backdrop color --backdrop-color 000034`):
  its pixels are always holes.
- **Over 512 px (Sweep):** a plane holds at most 512×512 px. **keep** leaves the
  size (the ROM handles it, for a streamed background), **shrink to fit**
  resizes it, **split** cuts it into the fewest pieces that fit, as even as they
  can be, and runs one sweep per piece, each in its own folder; `split.html`
  lists them and `split.json` gives the position of every piece. Gain, backdrop
  and transparency come from the whole image, so the pieces match. Command
  line: `--oversize none|resize|split`.
- **Padding and transparency (Sweep):** sides that are not multiples of 8 are
  padded on the bottom and right border with a colour you pick (untick it to
  require exact sides); an alpha channel is composited on the colour of
  "Behind transparent pixels". Command line: `--no-pad`, `--pad-color`,
  `--bg-color`.
- **Metrics:** mean and 95th-percentile ΔE (Lab), plus a *perceived* ΔE on a
  blurred copy in linear light, which is closer to what the eye sees with
  dithering. The numbers are a guide: trust your eyes.

## Regions

![Regions window](docs/screen_regions.png)

Some pictures want one recipe here and another there: the sky without dots,
the ground with Floyd-Steinberg, a building that must never go to shadow. The
**Regions** window (on the start screen, or **Mark regions…** under the
picture in the Background window) paints parts of the picture and gives each part
its own recipe:

- **Dither** and **Dots** (strength): any dither of the Sweep, or "Same as the
  Sweep".
- **Solid vs dots**: the region's own value, or the Sweep's.
- **Shadow**: same as the Sweep, **never** (the tiles stay normal) or
  **always** (the hardware darkens them). Only the shadow rows of the Sweep
  use it.
- **Second plane**: the region's own value, or the Sweep's. With the Sweep at
  0% only this region uses it, so the extra tiles go where they matter; a
  region at 0% never does.

Marks are painted in 8×8 cells of the source, the size of a tile, with a
brush, a rectangle, **Same colour** (click a tile: the touching tiles of a
similar colour are marked too, so a sky or a wall is one click) and an eraser;
the right button always unmarks. Ctrl+Z undoes, Ctrl+wheel zooms. Up to 8
regions. Unmarked tiles follow the Sweep's options, so every column of the
gallery changes only the unmarked part.

**Save regions** writes `<image>.regions.json` next to the image, and the
Sweep fills in the **Regions** field by itself for that image (**Clear** runs
a sweep without them; the file stays). The marks follow the picture through
the resize, the padding and the split, and every tile takes the region that
covers most of it. The sweep keeps a copy (`regions.json` in its folder), so
an export always matches the gallery, even if the marks change later.

The palettes are still shared by the whole picture: the regions compete for
the same 15 colours (×4 palettes), and a region does not get palettes of its
own. Command line: `--regions pic.regions.json`.

## Sprite converter

![Sprite window](docs/screen_sprite.png)

Convert the frames of a character in one go. Drop a **folder of frames** on
the Sprite window (or pick the files) and the frames are grouped into
animations by name: `walk_01.png`, `walk_02.png` → *walk*; `jump1.png`,
`jump2.png` → *jump*. Each animation becomes one row of the sprite sheet.

- **One palette for every frame:** 15 colours plus the transparent index 0,
  made from the pixels of all the frames together, so every frame matches.
  Or give a **palette file**; **Lock colours** (`RRGGBB, RRGGBB`) keeps
  colours that must stay exact (eyes, skin, a colour shared with another
  character); "leave 14 and 15 free" keeps them for PAL3 with
  shadow/highlight, where they are operators on sprites.
- **Transparency:** from the alpha channel, a key colour (such as magenta) or
  the border colour. **Clean edge** repairs the band of a few pixels along the
  edge, so a soft edge on a coloured background leaves no halo.
- **Frame size:** SGDK wants one size per sheet, in multiples of 8. "trim to
  fit" (the default) cuts every frame to the smallest box that holds the
  character in **every** frame, lined up on the **anchor** (bottom centre by
  default, so the feet stay on one line); "keep the canvas" only grows it to
  multiples of 8. The report gives the anchor point inside the frame, for
  placing the sprite in the game.
- **Output size:** or pick the size of every frame yourself, from a list of
  sizes or in tiles (multiples of 8, at most 248 px a side, as rescomp takes).
  "scale" fits the character to it (every frame alike, aspect kept); "crop"
  keeps the pixels and cuts what is outside, around the anchor.
- **Output line:** before you convert, the window shows the frame size and how
  it splits into **hardware sprites** (1 to 4 tiles a side, 8 to 32 px): how
  many per frame, their sizes (for example `2x 32x32 + 1x 32x16`), the worst
  line and the VRAM. It turns red when a frame needs more than **16 hardware
  sprites**, the most rescomp takes per frame. The split is an estimate:
  rescomp cuts with its own optimiser. The report lists every frame.
- **Dithering:** the same dithers, strengths, *Solid vs dots*, colour weight
  and grey mode as the Sweep, each painted with the shared palette. The
  ordered dithers are tied to the frame, so they stay put while the
  character stands still; error diffusion (Floyd and the others) changes its
  dots from frame to frame.
- **Gallery (`index.html`):** every variant **animated** next to the
  original, on a backdrop colour and at a speed you pick, with its numbers:
  colour error, **flicker** (how much the dots change between neighbouring
  frames where the picture did not), tiles per frame, and hardware sprites
  per frame and on the worst line (estimated with 32×32 blocks; rescomp may
  cut the frame its own way).
- **Export one variant:** the indexed sprite sheet (`name.png`), `name.pal`,
  `name.res` with the rescomp line (`SPRITE name "name.png" w h NONE time`,
  the time from the speed) and `report.md` with C code (`SPR_addSprite`,
  `SPR_setAnim`). Give a **res folder** to write them straight into your
  project.

Command line:

```
VDP_Studio.exe --run sprite-console run --source frames --dithering none,ordered2,ordered4 --name hero
VDP_Studio.exe --run sprite-console run --source frames --size 32x48 --fit fit
VDP_Studio.exe --run sprite-console run --source frames --transparency key --key-color FF00FF --edge-clean 2 --lock C80000 --reserve-ops
VDP_Studio.exe --run sprite-console export --run sprite_hero --variant ordered2_50 --res C:\game\res
```

## Tile editor

![Tile editor window](docs/screen_tile_editor.png)

Open an export folder (or its `res/` folder, the `.res` or `name16.png`; you can
also drag it onto the window). The image is shown as the Mega Drive shows it, on
the 8×8 grid, with zoom from 1× to 16× (Ctrl + mouse wheel).

- Click a tile to select it; drag or Shift+click for a rectangle.
- **Copy** (Ctrl+C), **Paste** (Ctrl+V, replaces the tiles at the selection; one
  copied tile fills a bigger selection), **Delete** (Del, empty tile in the
  backdrop colour), **Flip H** / **Flip V** (H, V; the Mega Drive mirrors tiles
  for free), **Undo** / **Redo** (Ctrl+Z, Ctrl+Y).
- **Priority** (P) turns the priority of the selected tiles on or off. With
  shadow/highlight (images exported in shadow mode), a low-priority tile is
  shown darkened, as on the console; without it, priority only puts the tile in
  front of or behind low-priority sprites. "show priority" paints the
  low-priority tiles red.
- **Where a tile is used:** select one tile and the bottom line says how many
  times the image uses it; every place is marked on the grid (blue: the same
  drawing, pink: the same drawing mirrored). It is the same tile in VRAM
  whatever palette each place uses. "mark where the selected tile is used"
  turns the marks off.
- **Edit pixels…** (E, or double click a tile) opens a window of its own with
  the 8×8 pixels of the selected tile, big, and the 16 colours of its
  palette: left click or drag paints, right click picks a pixel's colour. The
  change goes to every place that uses the tile (a mirrored place gets the
  pixel mirrored), or, if you choose, only to this place, which then becomes
  a tile of its own. The window follows the tile you select in the editor;
  each stroke is one undo step.
- **Tile palette** (keys 0-3) makes the selected tiles use another of the
  export's palettes. The colour numbers stay, so the tiles take the colours of
  the new palette; tick "keep the look" in the menu and every pixel takes the
  closest colour of the new palette instead (the drawing may change, so the
  tile count can change too).
- **Palettes…** (C) opens a window of its own with the palettes of the export.
  Click a colour to see how many pixels and tile places use it, how many of
  those pixels are on shadow tiles and its rank; the editor dims the rest of
  the image and frames the tiles that use it. The table lists every colour
  (click a column title to sort by the most or least used) and the top line
  names the most used, the least used and the unused ones, free to take
  another colour. Below, the 512 Mega Drive colours (one block per blue level)
  replace the selected colour with a click; "show colours as: shadow" shows
  them as a low-priority tile shows them with shadow/highlight. Colour 0 is
  the backdrop of every palette, so it changes in all of them.

  ![Palettes window of the Tile editor](docs/screen_tile_palettes.png)

- A copied tile keeps its palette and priority. The bottom line counts the
  unique tiles (mirrors included, as rescomp does) and the worst 320×224 view,
  next to the numbers when the file was opened.
- **Save** (Ctrl+S) rewrites `name16.png` (the first save keeps
  `name16.orig.png`), `name_map.json` (palette, shadow and priority per
  position) and `name_preview.png`. The `name_palN.pal` files are rewritten
  only when a palette colour changed (the first time keeps
  `name_palN.orig.pal`). The `.res` does not change: rebuild the project and
  the map and palettes follow.

## Output files

For the exported sample, or for a sweep variant:

- **Sweep, just the one you like:** each picture in `sweep.html` has its name
  under it (`p1_floyd_50_t1120_shadow`). In the window, the box
  **Export the picked result** lists the variants of the last sweep (or of an older
  sweep folder you browse to); pick one and press **Export this one**. The
  variant is computed again from the options saved in `sweep.json`, checked
  pixel by pixel against the gallery, and written to `export/<name>/res/`, or,
  with a **Name** and a **res folder**, straight into your project as
  `<name>.res` and its files (files of the same name there are replaced).
  Command line: `export --name wall --res C:\game\res`.
  In the console, drag a sweep folder into the window and type its number.
- **See it on a Mega Drive (emulated):** **Test ROM in BlastEm**, next to
  **Export this one**, exports the variant, builds a ROM that shows it with
  SGDK (the C code of `report.md`: both planes, shadow, the pad pans a picture
  bigger than the screen) and opens it in BlastEm. When the whole picture has
  more tiles than the video memory holds (a scrolling background with a tile
  cap per view), the ROM loads the tiles as the camera moves instead, as a game
  would: every view must then fit, with one tile of room on each side. The ROM
  stays in
  `export/<name>/rom/<name>.bin`, with its `main.c`. It needs
  [SGDK](https://github.com/Stephane-D/SGDK) and Java (SGDK reads the `.res`
  with it) and [BlastEm](https://www.retrodev.com/blastem/); the first time,
  the window asks for their folders when they are not in `C:\SGDK` and
  `C:\BlastEm`. Command line: `export ... --rom` (just the ROM) or
  `--blastem` (and open it); `--sgdk <folder>`.
- **Every variant at once:** the checkbox "Export ... of EVERY variant" (or
  `--export`) before the sweep.

| File | Content |
|---|---|
| `name16.png` | Indexed PNG: bits 0-3 colour, 4-5 palette, 7 priority (0 = shadowed tile). Ready for `rescomp`. |
| `name_pal0..3.pal` | The palettes (JASC-PAL). Index 0 is the shared backdrop. |
| `name.res` | SGDK resource file. |
| `name_map.json` | Palette and normal/shadow for every tile position. |
| `name_preview.png` | RGB preview of what the Mega Drive shows. |
| `name_front16.png`, `name_front_map.json` | Only with the **second plane**: the image of plane A and its map. Same palettes; both images are in `name.res`. |
| `report.md` | Tile measurement, palettes and sample C code (plane A, free scroll on the pad). |

## Command line

```
VDP_Studio.exe --run sweep-console sweep --source pic.png --palettes 1,2 --dithering none,floyd,riemersma --modes normal,shadow --max-tiles 900,700 --export
VDP_Studio.exe --run sweep-console export --sweep sweep_pic --variant p1_floyd_50_t900_shadow --name wall --res res
VDP_Studio.exe --run sweep-console export --sweep sweep_pic --variant 3 --blastem
VDP_Studio.exe --run sweep-console sweep --source tall.png --oversize split --palettes 2 --dithering ordered2 --solid 0.6
VDP_Studio.exe --run sweep-console sweep --source pic.png --resize x224 --resize-method area --palettes 1 --modes shadow
VDP_Studio.exe --run sweep-console sweep --source pic.png --regions pic.regions.json --dithering ordered4 --modes normal,shadow
VDP_Studio.exe --run sweep-console sweep --source pic.png --palettes 2 --dithering none,floyd --second 0,50
VDP_Studio.exe --run sweep-console sweep --source pic.png --palettes 1,2 --dithering none,floyd --fine
```

`export --sweep <folder>` without `--variant` lists the variants with their
numbers; `--variant` takes a name, a number or a comma list.

Add `--help` after `sweep` or `export` for every option. The sweep runs several
variants at once on several CPU cores (`--workers N`; default: cores − 1, limited
by free memory). Useful sweep flags:
`--palette-dither none` (one shared palette, faster), `--shadow-late` (shadow
decided per finished tile, at the end), `--full` (full-size previews), `--view-height 240` (PAL).

**Variations** ("Variations" in the Sweep window, `--variations N`): every
combination runs N times, with seed 0, 1, 2… or from the **first seed** you
pick ("First seed" in the window, `--seed`): first seed 9 with 1 variation runs
seed 9 alone, first seed 7 with 3 variations runs 7, 8 and 9. The seed changes
where the palette search starts (and, when the tile cap applies to the whole
image, which tiles are merged), so each variation is another take on the same
task; the gallery shows one row per seed. With a palette file and the cap per
view, every seed gives the same picture. The same options and the same seed always give the same picture, on any
number of CPU processes. Variation 0 is the picture a sweep without
variations makes; the others are named `..._s1`, `..._s2` and export like any
variant.

## Known limitations

- **Tile reduction is slow on big images.** A wide scrolling background with a
  tight per-view budget can take several minutes per variant. The sweep runs
  variants in parallel on several cores, but each variant still uses one.
- **Highlight is measured, not exported.** On hardware it needs sprites over the
  area; the tool tells you how many and whether they fit.
- **Shadow works per 8×8 tile.** The tool softens the border of shadow regions on
  smooth areas, but a faint tile staircase can remain on a gradient.
- **The second plane does not bring every colour back.** Its palettes are
  fitted to the whole picture, so a small spot of a rare colour (a red mushroom
  in a green forest) can still lose it. The tile editor opens each of the two
  images by itself; the saved preview shows both.
- **The test ROM shows the picture, not a game.** Highlight is not in it (it
  needs sprites). A scrolling picture gets a ROM only when every view, with one
  tile of room on each side (43×31 tiles), fits the 1520 tiles of video memory;
  with two planes and many dots that can take a lower tile cap than the Sweep's
  automatic one, and the message says how much lower. The code in `report.md`
  loads the whole picture at once: for a big scrolling picture your game has to
  load the tiles as it scrolls (the ROM's `main.c` is one way).
- **The numbers are a guide, not a judge.** ΔE measures how far each pixel is
  from the original; it does not see whether a gradient became a step or a
  flat area got noisy. When the numbers and your eyes disagree, trust your eyes.
- **Images up to 512×512 px fit one VDP plane.** Bigger images are converted
  as they are, shrunk or split into pieces (Sweep, "Over 512 px"), but
  streaming or stitching them on screen is up to your ROM code.
- **Windows build only.** The source also runs on macOS and Linux, but only the
  Windows `.exe` is tested and released.

## Running from source

Python 3.10+ on Windows, macOS or Linux:

```
cd VDP-Studio
pip install -r requirements.txt
python src/md_tools.py
```

`numba` is optional (it makes the dithering about 50× faster). To build the
single-file `.exe`: `pip install pyinstaller` and `python build.py`.

## License and credits

MIT, see [LICENSE](LICENSE). © 2026 RenRetroDev.

The release bundles third-party libraries (Python, Qt/PySide6, NumPy, SciPy,
Pillow, Numba); see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

The example photo comes from Unsplash (Unsplash License). Sonic the Hedgehog is a
trademark of SEGA. This project is not affiliated with or endorsed by SEGA.
