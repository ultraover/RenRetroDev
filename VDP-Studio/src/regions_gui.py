#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Regions window (v2.18): mark parts of a picture to convert them differently.

Run:
    python regions_gui.py [image]

The author paints regions over the picture (the sky, the ground, a building)
and gives each one its own recipe: dither, dot strength, solid vs dots and a
shadow rule. The marks go to <image>.regions.json, next to the image, and the
Sweep uses them: the marked parts follow their recipe, the rest of the picture
follows the sweep. Marks are painted in 8x8 cells of the source, the size of a
Mega Drive tile.
"""
import argparse
import os
import sys
from collections import deque

import numpy as np
from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import (QAction, QColor, QIcon, QImage, QKeySequence, QPainter, QPen,
                           QPixmap)
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QCheckBox, QColorDialog, QComboBox, QFileDialog,
    QFormLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QMessageBox, QPushButton, QRadioButton, QScrollArea, QSlider,
    QSpinBox, QVBoxLayout, QWidget,
)

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import md_fundo_v2 as md  # noqa: E402
from ui_style import TOOL_STYLE  # noqa: E402

COLORS = ("#4da6ff", "#ff8c1a", "#33cc55", "#e64ce6", "#ffe633", "#1ad9d9",
          "#ff3333", "#f2f2f2")
ZOOMS = (("Fit width", 0.0), ("1×", 1.0), ("2×", 2.0), ("3×", 3.0), ("4×", 4.0),
         ("6×", 6.0), ("8×", 8.0), ("12×", 12.0))
SAME = "Same as the Sweep"
DITHER_TIPS = {
    "none": "no dots: each pixel takes the nearest colour (flat bands on a gradient)",
    "ordered2": "fine 2x2 checkerboard between neighbouring colours",
    "ordered4": "regular 4x4 pattern",
    "ordered8": "regular 8x8 pattern, more tones",
    "floyd": "error diffusion: grainy, follows the detail",
    "atkinson": "error diffusion, lighter grain",
    "stucki": "error diffusion, smoother grain",
    "halftone": "printed-dot pattern",
    "bluenoise": "even random-looking pattern",
    "riemersma": "error diffusion along a curve, less directional",
    "diagonal4": "pattern dither, 4 colours per 2x2 cell, diagonal (Bayer)",
    "horizontal4": "pattern dither, 4 colours per 2x2 cell, horizontal lines",
    "vertical4": "pattern dither, 4 colours per 2x2 cell, vertical lines (blend on composite)",
    "diagonal2": "pattern dither, 2 colours, checkerboard",
    "horizontal2": "pattern dither, 2 colours, horizontal lines",
    "vertical2": "pattern dither, 2 colours, vertical lines (blend on composite)",
}
SHADOW = (("free", "Same as the Sweep"),
          ("never", "Never shadow (these tiles stay normal)"),
          ("always", "Always shadow (these tiles go dark)"))


class Canvas(QWidget):
    """The picture, the marks on top and the mouse that paints them."""
    hover = Signal(int, int)

    def __init__(self, win):
        super().__init__()
        self.win = win
        self.img = None
        self.overlay = None
        self.zoom = 1.0
        self.grid = True
        self.opacity = 0.45
        self.drag = None          # (button, start cell) while a button is down
        self.last = None
        self.rect_end = None
        self.cursor_cell = None
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)

    # ---- geometry
    def cell_size(self):
        return 8.0 * self.zoom

    def set_zoom(self, z):
        self.zoom = max(0.25, float(z))
        if self.img is not None:
            self.setFixedSize(max(1, int(round(self.img.width() * self.zoom))),
                              max(1, int(round(self.img.height() * self.zoom))))
        self.update()

    def cell_at(self, pos):
        c = self.cell_size()
        cy, cx = int(pos.y() // c), int(pos.x() // c)
        ch, cw = self.win.cells.shape
        if 0 <= cy < ch and 0 <= cx < cw:
            return cy, cx
        return None

    # ---- drawing
    def paintEvent(self, e):
        p = QPainter(self)
        r = e.rect()
        p.fillRect(r, QColor("#101216"))
        if self.img is None:
            return
        z = self.zoom
        sx0, sy0 = max(0, int(r.left() / z)), max(0, int(r.top() / z))
        sx1 = min(self.img.width(), int(r.right() / z) + 2)
        sy1 = min(self.img.height(), int(r.bottom() / z) + 2)
        if sx1 > sx0 and sy1 > sy0:
            p.drawImage(QRectF(sx0 * z, sy0 * z, (sx1 - sx0) * z, (sy1 - sy0) * z),
                        self.img, QRectF(sx0, sy0, sx1 - sx0, sy1 - sy0))
        c = self.cell_size()
        ch, cw = self.win.cells.shape
        cx0, cy0 = max(0, int(r.left() / c)), max(0, int(r.top() / c))
        cx1, cy1 = min(cw, int(r.right() / c) + 2), min(ch, int(r.bottom() / c) + 2)
        if self.overlay is not None and cx1 > cx0 and cy1 > cy0:
            p.setOpacity(self.opacity)
            p.drawImage(QRectF(cx0 * c, cy0 * c, (cx1 - cx0) * c, (cy1 - cy0) * c),
                        self.overlay, QRectF(cx0, cy0, cx1 - cx0, cy1 - cy0))
            p.setOpacity(1.0)
        if self.grid and c >= 6:
            p.setPen(QPen(QColor(0, 0, 0, 70), 1))
            for x in range(cx0, cx1 + 1):
                p.drawLine(int(x * c), int(cy0 * c), int(x * c), int(cy1 * c))
            for y in range(cy0, cy1 + 1):
                p.drawLine(int(cx0 * c), int(y * c), int(cx1 * c), int(y * c))
        # what the mouse is about to mark
        tool = self.win.tool()
        if self.drag is not None and tool == "rect" and self.rect_end is not None:
            (y0, x0), (y1, x1) = self.drag[1], self.rect_end
            ya, yb, xa, xb = min(y0, y1), max(y0, y1), min(x0, x1), max(x0, x1)
            p.setPen(QPen(QColor("#ffffff"), 2, Qt.DashLine))
            p.drawRect(QRectF(xa * c, ya * c, (xb - xa + 1) * c, (yb - ya + 1) * c))
        elif self.cursor_cell is not None and tool in ("brush", "erase"):
            y, x = self.cursor_cell
            s = self.win.sp_size.value()
            ya, xa = y - (s - 1) // 2, x - (s - 1) // 2
            p.setPen(QPen(QColor("#ffffff"), 1, Qt.DashLine))
            p.drawRect(QRectF(xa * c, ya * c, s * c, s * c))

    # ---- mouse
    def mousePressEvent(self, e):
        cell = self.cell_at(e.position().toPoint())
        if cell is None or self.img is None:
            return
        btn = e.button()
        if btn not in (Qt.LeftButton, Qt.RightButton):
            return
        tool = self.win.tool()
        erase = btn == Qt.RightButton or tool == "erase"
        if tool == "fill" and not erase:
            self.win.push_undo()
            self.win.fill_similar(cell)
            return
        self.win.push_undo()
        self.drag = (btn, cell, erase)
        self.last = cell
        if tool == "rect":
            self.rect_end = cell
            self.update()
        else:
            self.win.stamp(cell, erase)

    def mouseMoveEvent(self, e):
        cell = self.cell_at(e.position().toPoint())
        if cell != self.cursor_cell:
            self.cursor_cell = cell
            if cell is not None:
                self.hover.emit(*cell)
            self.update()
        if self.drag is None or cell is None:
            return
        if self.win.tool() == "rect":
            self.rect_end = cell
            self.update()
            return
        # every cell between the last one and this one, so a fast stroke has no gaps
        (y0, x0), (y1, x1) = self.last, cell
        n = max(abs(y1 - y0), abs(x1 - x0), 1)
        for k in range(1, n + 1):
            self.win.stamp((round(y0 + (y1 - y0) * k / n), round(x0 + (x1 - x0) * k / n)),
                           self.drag[2], refresh=False)
        self.win.refresh_marks()
        self.last = cell

    def mouseReleaseEvent(self, e):
        if self.drag is None:
            return
        if self.win.tool() == "rect" and self.rect_end is not None:
            self.win.fill_rect(self.drag[1], self.rect_end, self.drag[2])
        self.drag = None
        self.rect_end = None
        self.win.stroke_done()
        self.update()

    def leaveEvent(self, e):
        self.cursor_cell = None
        self.update()

    def wheelEvent(self, e):
        if e.modifiers() & Qt.ControlModifier:
            self.win.zoom_step(1 if e.angleDelta().y() > 0 else -1,
                               e.position().toPoint())
            e.accept()
        else:
            e.ignore()


class RegionsWindow(QWidget):
    saved = Signal(str)

    def __init__(self, source=""):
        super().__init__()
        self.setWindowTitle("VDP Studio · Regions")
        self.resize(1250, 900)
        self.setAcceptDrops(True)
        self.source = ""
        self.rgb = None
        self.cells = np.zeros((1, 1), np.uint8)
        self.cell_lab = None
        self.recipes = []
        self.undo = deque(maxlen=100)
        self.redo = []
        self.dirty = False
        self._loading = False

        self.setStyleSheet(TOOL_STYLE)
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 10, 14, 10)
        root.setSpacing(8)
        top = QHBoxLayout()
        title = QLabel("Regions")
        title.setObjectName("title")
        top.addWidget(title)
        top.addSpacing(16)
        top.addWidget(QLabel("Image:"))
        self.ed_source = QLineEdit()
        self.ed_source.setReadOnly(True)
        self.ed_source.setPlaceholderText("drop/select the image you will convert in the Sweep")
        top.addWidget(self.ed_source, 1)
        bt = QPushButton("Browse…")
        bt.clicked.connect(self.browse)
        top.addWidget(bt)
        root.addLayout(top)

        body = QHBoxLayout()
        body.setSpacing(12)
        root.addLayout(body, 1)
        side = QWidget()
        side.setFixedWidth(370)
        sl = QVBoxLayout(side)
        sl.setContentsMargins(0, 0, 0, 0)
        body.addWidget(side)

        # ---- regions list
        g = QGroupBox("Regions (the rest of the picture follows the Sweep)")
        gl = QVBoxLayout(g)
        self.list = QListWidget()
        self.list.setMaximumHeight(150)
        self.list.currentRowChanged.connect(self.region_selected)
        gl.addWidget(self.list)
        row = QHBoxLayout()
        self.bt_add = QPushButton("Add region")
        self.bt_add.clicked.connect(self.add_region)
        row.addWidget(self.bt_add)
        self.bt_del = QPushButton("Remove")
        self.bt_del.clicked.connect(self.remove_region)
        row.addWidget(self.bt_del)
        gl.addLayout(row)
        sl.addWidget(g)

        # ---- recipe of the selected region
        g = QGroupBox("Recipe of the selected region")
        f = QFormLayout(g)
        nr = QHBoxLayout()
        self.ed_name = QLineEdit()
        self.ed_name.textEdited.connect(self.recipe_changed)
        nr.addWidget(self.ed_name, 1)
        self.bt_color = QPushButton()
        self.bt_color.setObjectName("tool")
        self.bt_color.setFixedWidth(42)
        self.bt_color.setToolTip("Colour of the marks (only on screen)")
        self.bt_color.clicked.connect(self.pick_color)
        nr.addWidget(self.bt_color)
        f.addRow("Name:", nr)
        self.cb_dither = QComboBox()
        self.cb_dither.addItem(SAME, None)
        for d in md.DITHERS:
            self.cb_dither.addItem(d, d)
            self.cb_dither.setItemData(self.cb_dither.count() - 1,
                                       DITHER_TIPS.get(d, ""), Qt.ToolTipRole)
        self.cb_dither.currentIndexChanged.connect(self.recipe_changed)
        f.addRow("Dither:", self.cb_dither)
        dr = QHBoxLayout()
        self.ck_strength = QCheckBox("own value")
        self.ck_strength.setToolTip("Unticked: the Sweep's dither strength")
        self.ck_strength.toggled.connect(self.recipe_changed)
        dr.addWidget(self.ck_strength)
        self.sp_strength = QSpinBox()
        self.sp_strength.setRange(0, 100)
        self.sp_strength.setValue(50)
        self.sp_strength.setSuffix(" %")
        self.sp_strength.setToolTip("Dither strength: 0 = no dots, 50 = medium, "
                                    "100 = most dots (nothing "
                                    "changes with dither none)")
        self.sp_strength.valueChanged.connect(self.recipe_changed)
        dr.addWidget(self.sp_strength)
        dr.addStretch(1)
        f.addRow("Dots:", dr)
        sr = QHBoxLayout()
        self.ck_solid = QCheckBox("own value")
        self.ck_solid.setToolTip("Unticked: the Sweep's solid vs dots value")
        self.ck_solid.toggled.connect(self.recipe_changed)
        sr.addWidget(self.ck_solid)
        self.sp_solid = QSpinBox()
        self.sp_solid.setRange(0, 100)
        self.sp_solid.setValue(50)
        self.sp_solid.setSuffix(" %")
        self.sp_solid.setToolTip("50% = normal; higher draws fewer dots, lower more")
        self.sp_solid.valueChanged.connect(self.recipe_changed)
        sr.addWidget(self.sp_solid)
        sr.addStretch(1)
        f.addRow("Solid vs dots:", sr)
        self.cb_shadow = QComboBox()
        for k, label in SHADOW:
            self.cb_shadow.addItem(label, k)
        self.cb_shadow.setToolTip("Only in the shadow rows of the Sweep. Never: the "
                                  "tiles stay normal.\nAlways: the tiles take shadow "
                                  "(the hardware darkens them).")
        self.cb_shadow.currentIndexChanged.connect(self.recipe_changed)
        f.addRow("Shadow:", self.cb_shadow)
        dr = QHBoxLayout()
        self.ck_second = QCheckBox("own value")
        self.ck_second.setToolTip("Unticked: the Sweep's second plane value")
        self.ck_second.toggled.connect(self.recipe_changed)
        dr.addWidget(self.ck_second)
        self.sp_second = QSpinBox()
        self.sp_second.setRange(0, 100)
        self.sp_second.setValue(50)
        self.sp_second.setSuffix(" %")
        self.sp_second.setToolTip(
            "Two palettes on one tile, with plane A over plane B (2 palettes or more).\n"
            "0% = never in this region; higher uses it on more tiles. With the Sweep\n"
            "at 0%, only this region uses the second plane.")
        self.sp_second.valueChanged.connect(self.recipe_changed)
        dr.addWidget(self.sp_second)
        dr.addStretch(1)
        f.addRow("Second plane:", dr)
        self.recipe_box = g
        sl.addWidget(g)

        # ---- marking tools
        g = QGroupBox("Mark")
        tl = QVBoxLayout(g)
        tr = QHBoxLayout()
        self.tools = QButtonGroup(self)
        for i, (k, label, tip) in enumerate((
                ("brush", "Brush", "Paint tiles with the selected region"),
                ("rect", "Rectangle", "Drag a rectangle of tiles"),
                ("fill", "Same colour", "Click a tile: the touching tiles of a similar "
                                        "colour are marked too (a sky, a wall)"),
                ("erase", "Eraser", "Unmark (the right button always unmarks)"))):
            rb = QRadioButton(label)
            rb.setToolTip(tip)
            rb.setProperty("tool", k)
            self.tools.addButton(rb, i)
            tr.addWidget(rb)
            if i == 0:
                rb.setChecked(True)
        tl.addLayout(tr)
        pr = QHBoxLayout()
        pr.addWidget(QLabel("Brush:"))
        self.sp_size = QSpinBox()
        self.sp_size.setRange(1, 32)
        self.sp_size.setValue(2)
        self.sp_size.setSuffix(" tiles")
        pr.addWidget(self.sp_size)
        pr.addSpacing(10)
        pr.addWidget(QLabel("Similar within:"))
        self.sp_tol = QSpinBox()
        self.sp_tol.setRange(1, 60)
        self.sp_tol.setValue(8)
        self.sp_tol.setSuffix(" dE")
        self.sp_tol.setToolTip("Same colour: how different two touching tiles may be "
                               "(average colour, dE). Higher takes more.")
        pr.addWidget(self.sp_tol)
        pr.addStretch(1)
        tl.addLayout(pr)
        ur = QHBoxLayout()
        self.bt_undo = QPushButton("Undo")
        self.bt_undo.clicked.connect(self.do_undo)
        self.bt_undo.setObjectName("tool")
        ur.addWidget(self.bt_undo)
        self.bt_redo = QPushButton("Redo")
        self.bt_redo.clicked.connect(self.do_redo)
        self.bt_redo.setObjectName("tool")
        ur.addWidget(self.bt_redo)
        self.bt_clear = QPushButton("Unmark this region")
        self.bt_clear.clicked.connect(self.clear_region)
        self.bt_clear.setObjectName("tool")
        ur.addWidget(self.bt_clear)
        tl.addLayout(ur)
        sl.addWidget(g)

        # ---- view
        g = QGroupBox("View")
        vl = QFormLayout(g)
        self.cb_zoom = QComboBox()
        for label, z in ZOOMS:
            self.cb_zoom.addItem(label, z)
        self.cb_zoom.currentIndexChanged.connect(self.apply_zoom)
        vl.addRow("Zoom (Ctrl+wheel):", self.cb_zoom)
        orow = QHBoxLayout()
        self.sl_op = QSlider(Qt.Horizontal)
        self.sl_op.setRange(10, 90)
        self.sl_op.setValue(45)
        self.sl_op.valueChanged.connect(self.view_changed)
        orow.addWidget(self.sl_op, 1)
        self.ck_grid = QCheckBox("tile grid")
        self.ck_grid.setChecked(True)
        self.ck_grid.toggled.connect(self.view_changed)
        orow.addWidget(self.ck_grid)
        vl.addRow("Marks:", orow)
        sl.addWidget(g)

        self.lb_stats = QLabel("")
        self.lb_stats.setWordWrap(True)
        sl.addWidget(self.lb_stats)
        sl.addStretch(1)
        self.lb_help = QLabel(
            "Left button marks, right button unmarks. Each 8×8 cell is one tile "
            "of the source. In the Sweep, the marked tiles follow their recipe; "
            "the palettes are still shared by the whole picture.")
        self.lb_help.setWordWrap(True)
        self.lb_help.setObjectName("hint")
        sl.addWidget(self.lb_help)
        self.bt_save = QPushButton("Save regions")
        self.bt_save.setObjectName("primary")
        self.bt_save.setCursor(Qt.PointingHandCursor)
        self.bt_save.clicked.connect(self.save)
        sl.addWidget(self.bt_save)
        self.lb_saved = QLabel("")
        self.lb_saved.setWordWrap(True)
        self.lb_saved.setTextInteractionFlags(Qt.TextSelectableByMouse)
        sl.addWidget(self.lb_saved)

        self.canvas = Canvas(self)
        self.canvas.hover.connect(self.show_hover)
        self.scroll = QScrollArea()
        self.scroll.setWidget(self.canvas)
        self.scroll.setAlignment(Qt.AlignCenter)
        self.scroll.setObjectName("canvas")
        body.addWidget(self.scroll, 1)

        for keys, fn in ((QKeySequence.Undo, self.do_undo), (QKeySequence.Redo, self.do_redo),
                         (QKeySequence.Save, self.save)):
            act = QAction(self)
            act.setShortcut(keys)
            act.triggered.connect(fn)
            self.addAction(act)
        self.update_enabled()
        if source:
            self.open_image(source)

    # ------------------------------------------------------------------ image
    def browse(self):
        p, _ = QFileDialog.getOpenFileName(self, "Image", os.path.dirname(self.source),
                                           "Images (*.png *.bmp *.gif *.jpg *.jpeg)")
        if p:
            self.open_image(p)

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        for u in e.mimeData().urls():
            if u.isLocalFile() and os.path.isfile(u.toLocalFile()):
                self.open_image(u.toLocalFile())
                break

    def open_image(self, path):
        if not self.ask_save():
            return
        try:
            rgb = md.load(path)
        except BaseException as exc:      # SystemExit too: never close the window
            QMessageBox.warning(self, "Image", f"Could not open the image:\n\n{exc}")
            return
        self.source = os.path.abspath(path)
        self.ed_source.setText(self.source)
        self.rgb = np.ascontiguousarray(rgb[..., :3], np.uint8)
        h, w = self.rgb.shape[:2]
        ch, cw = -(-h // 8), -(-w // 8)
        self.cells = np.zeros((ch, cw), np.uint8)
        self.recipes = []
        self.undo.clear()
        self.redo = []
        # average colour of every cell, for "Same colour"
        pad = np.pad(self.rgb, ((0, ch * 8 - h), (0, cw * 8 - w), (0, 0)), mode="edge")
        mean = pad.reshape(ch, 8, cw, 8, 3).mean(axis=(1, 3))
        self.cell_lab = md.true_lab(mean.reshape(-1, 3).astype(np.float64)).reshape(ch, cw, 3)
        img = QImage(self.rgb.data, w, h, 3 * w, QImage.Format_RGB888).copy()
        self.canvas.img = img
        note = ""
        rp = md.regions_path_for(self.source)
        if os.path.isfile(rp):
            try:
                reg = md.load_regions(rp)
                if reg["mask"].shape != (h, w):
                    note = (f"The saved regions were marked on a {reg['mask'].shape[1]}x"
                            f"{reg['mask'].shape[0]} picture; this one is {w}x{h}. "
                            "Mark it again (saving replaces the old file).")
                else:
                    self.recipes = reg["recipes"]
                    self.cells = np.ascontiguousarray(reg["mask"][::8, ::8])
                    note = f"Opened {os.path.basename(rp)}."
            except SystemExit as exc:
                note = f"Could not read {os.path.basename(rp)}: {exc}"
        self._loading = True
        self.list.clear()
        for rc in self.recipes:
            self.list.addItem(self._item(rc))
        self._loading = False
        if not self.recipes:
            self.add_region(mark_dirty=False)
        self.list.setCurrentRow(0)
        self.dirty = False
        self.lb_saved.setText(note)
        self.apply_zoom()
        self.refresh_marks()
        self.update_title()

    # ------------------------------------------------------------------ regions
    def _item(self, rc):
        pm = QPixmap(14, 14)
        pm.fill(QColor(rc["color"]))
        icon = QIcon(pm)
        icon.addPixmap(pm, QIcon.Selected)     # not tinted when the row is picked
        return QListWidgetItem(icon, rc["name"])

    def current(self):
        r = self.list.currentRow()
        return r if 0 <= r < len(self.recipes) else -1

    def add_region(self, *_, mark_dirty=True):
        if self.rgb is None:
            return
        if len(self.recipes) >= md.REGION_MAX:
            QMessageBox.information(self, "Regions", f"At most {md.REGION_MAX} regions.")
            return
        # the colour farthest from the ones in use, so two regions never look alike
        used = [QColor(rc["color"]) for rc in self.recipes]

        def gap(hexv):
            q = QColor(hexv)
            return min([(q.red() - u.red()) ** 2 + (q.green() - u.green()) ** 2
                        + (q.blue() - u.blue()) ** 2 for u in used] or [1 << 30])
        color = max(COLORS, key=gap)
        names = {rc["name"] for rc in self.recipes}
        k = 1
        while f"Region {k}" in names:
            k += 1
        rc = md.region_recipe({"name": f"Region {k}", "color": color})
        self.recipes.append(rc)
        self.list.addItem(self._item(rc))
        self.list.setCurrentRow(len(self.recipes) - 1)
        if mark_dirty:
            self.set_dirty()
        self.update_enabled()

    def remove_region(self):
        r = self.current()
        if r < 0:
            return
        n = int((self.cells == r + 1).sum())
        if n and QMessageBox.question(
                self, "Remove region",
                f"Remove \"{self.recipes[r]['name']}\" and its {n} marked tiles?") \
                != QMessageBox.Yes:
            return
        self.push_undo()
        c = self.cells
        c[c == r + 1] = 0
        c[c > r + 1] -= 1
        del self.recipes[r]
        self.undo.clear()            # the numbers moved: the old states no longer fit
        self.redo = []
        self.list.takeItem(r)
        self.list.setCurrentRow(min(r, len(self.recipes) - 1))
        self.set_dirty()
        self.refresh_marks()
        self.update_enabled()

    def region_selected(self, r):
        if r < 0 or r >= len(self.recipes):
            self.update_enabled()
            return
        rc = self.recipes[r]
        self._loading = True
        self.ed_name.setText(rc["name"])
        self._paint_color_button(rc["color"])
        self.cb_dither.setCurrentIndex(max(0, self.cb_dither.findData(rc["dithering"])))
        st = rc.get("dither_strength")
        self.ck_strength.setChecked(st is not None)
        self.sp_strength.setValue(int(round(md.strength_pct(st))))
        self.ck_solid.setChecked(rc["solid"] is not None)
        self.sp_solid.setValue(int(round(100 * (0.5 if rc["solid"] is None else rc["solid"]))))
        self.cb_shadow.setCurrentIndex(max(0, self.cb_shadow.findData(rc["shadow"])))
        se = rc.get("second")
        self.ck_second.setChecked(se is not None)
        self.sp_second.setValue(int(round(100 * (0.5 if se is None else se))))
        self._loading = False
        self.update_enabled()

    def recipe_changed(self, *_):
        if self._loading:
            return
        r = self.current()
        if r < 0:
            return
        rc = self.recipes[r]
        rc["name"] = self.ed_name.text().strip() or f"Region {r + 1}"
        rc["dithering"] = self.cb_dither.currentData()
        rc["dither_strength"] = (str(self.sp_strength.value()) if self.ck_strength.isChecked()
                                 else None)
        rc["solid"] = self.sp_solid.value() / 100.0 if self.ck_solid.isChecked() else None
        rc["shadow"] = self.cb_shadow.currentData()
        rc["second"] = self.sp_second.value() / 100.0 if self.ck_second.isChecked() else None
        self.list.item(r).setText(rc["name"])
        self.set_dirty()
        self.update_enabled()

    def _paint_color_button(self, hexv):
        pm = QPixmap(22, 14)
        pm.fill(QColor(hexv))
        self.bt_color.setIcon(QIcon(pm))

    def pick_color(self):
        r = self.current()
        if r < 0:
            return
        c = QColorDialog.getColor(QColor(self.recipes[r]["color"]), self, "Colour of the marks")
        if c.isValid():
            self.recipes[r]["color"] = c.name()
            self._paint_color_button(c.name())
            self.list.item(r).setIcon(self._item(self.recipes[r]).icon())
            self.set_dirty()
            self.refresh_marks()

    # ------------------------------------------------------------------ marking
    def tool(self):
        b = self.tools.checkedButton()
        return b.property("tool") if b is not None else "brush"

    def push_undo(self):
        self.undo.append(self.cells.copy())
        self.redo = []

    def do_undo(self):
        if self.undo:
            self.redo.append(self.cells.copy())
            self.cells = self.undo.pop()
            self.set_dirty()
            self.refresh_marks()

    def do_redo(self):
        if self.redo:
            self.undo.append(self.cells.copy())
            self.cells = self.redo.pop()
            self.set_dirty()
            self.refresh_marks()

    def _value(self, erase):
        return 0 if erase else self.current() + 1

    def stamp(self, cell, erase, refresh=True):
        v = self._value(erase)
        if v < 0 or (not erase and self.current() < 0):
            return
        s = self.sp_size.value()
        y, x = cell
        y0, x0 = max(0, y - (s - 1) // 2), max(0, x - (s - 1) // 2)
        self.cells[y0:y - (s - 1) // 2 + s, x0:x - (s - 1) // 2 + s] = v
        if refresh:
            self.refresh_marks()

    def fill_rect(self, a, b, erase):
        if not erase and self.current() < 0:
            return
        (y0, x0), (y1, x1) = a, b
        self.cells[min(y0, y1):max(y0, y1) + 1, min(x0, x1):max(x0, x1) + 1] = \
            self._value(erase)
        self.refresh_marks()

    def fill_similar(self, cell):
        """The touching cells of a similar average colour (step by step, so a
        gradient sky is taken whole, but never far from the clicked colour)."""
        if self.current() < 0 or self.cell_lab is None:
            return
        tol = float(self.sp_tol.value())
        lab = self.cell_lab
        ch, cw = self.cells.shape
        seen = np.zeros((ch, cw), bool)
        seed = lab[cell]
        q = deque([cell])
        seen[cell] = True
        while q:
            y, x = q.popleft()
            for ny, nx in ((y - 1, x), (y + 1, x), (y, x - 1), (y, x + 1)):
                if 0 <= ny < ch and 0 <= nx < cw and not seen[ny, nx]:
                    d = np.sqrt(((lab[ny, nx] - lab[y, x]) ** 2).sum())
                    far = np.sqrt(((lab[ny, nx] - seed) ** 2).sum())
                    if d <= tol and far <= 4 * tol:
                        seen[ny, nx] = True
                        q.append((ny, nx))
        self.cells[seen] = self.current() + 1
        self.refresh_marks()
        self.stroke_done()

    def clear_region(self):
        r = self.current()
        if r < 0 or not (self.cells == r + 1).any():
            return
        self.push_undo()
        self.cells[self.cells == r + 1] = 0
        self.refresh_marks()
        self.stroke_done()

    def stroke_done(self):
        if self.undo and np.array_equal(self.undo[-1], self.cells):
            self.undo.pop()          # nothing changed: no undo step
            return
        self.set_dirty()

    def refresh_marks(self):
        ch, cw = self.cells.shape
        table = np.zeros((md.REGION_MAX + 1, 4), np.uint8)
        for i, rc in enumerate(self.recipes, 1):
            c = QColor(rc["color"])
            table[i] = (c.red(), c.green(), c.blue(), 255)
        rgba = np.ascontiguousarray(table[self.cells])
        self.canvas.overlay = QImage(rgba.data, cw, ch, 4 * cw, QImage.Format_RGBA8888).copy()
        self.canvas.update()
        self.update_stats()

    def update_stats(self):
        if self.rgb is None:
            self.lb_stats.setText("")
            return
        total = self.cells.size
        lines = []
        for i, rc in enumerate(self.recipes, 1):
            n = int((self.cells == i).sum())
            line = md.region_summary([rc])[0].split(": ", 1)[1]
            lines.append(f"<span style='color:{rc['color']}'>&#9632;</span> "
                         f"<b>{rc['name']}</b>: {n} tiles · {line}")
        free = int((self.cells == 0).sum())
        lines.append(f"Not marked: {free} of {total} tiles (follow the Sweep)")
        self.lb_stats.setText("<br>".join(lines))

    def show_hover(self, y, x):
        if self.rgb is None:
            return
        v = int(self.cells[y, x])
        name = self.recipes[v - 1]["name"] if v else "not marked"
        self.setWindowTitle(f"{self._title()} · tile x={x} y={y} ({x * 8},{y * 8} px) · {name}")

    # ------------------------------------------------------------------ view
    def apply_zoom(self, *_):
        if self.canvas.img is None:
            return
        z = self.cb_zoom.currentData()
        if not z:
            avail = self.scroll.viewport().width() - 4
            z = max(0.25, min(12.0, avail / max(1, self.canvas.img.width())))
        self.canvas.set_zoom(z)

    def zoom_step(self, d, pos):
        old = self.canvas.zoom
        steps = [z for _, z in ZOOMS if z]
        if d > 0:
            z = next((s for s in steps if s > old + 1e-6), steps[-1])
        else:
            z = next((s for s in reversed(steps) if s < old - 1e-6), steps[0])
        if abs(z - old) < 1e-6:
            return
        i = self.cb_zoom.findData(z)
        hb, vb = self.scroll.horizontalScrollBar(), self.scroll.verticalScrollBar()
        vx, vy = pos.x() - hb.value(), pos.y() - vb.value()
        self.cb_zoom.blockSignals(True)
        self.cb_zoom.setCurrentIndex(i)
        self.cb_zoom.blockSignals(False)
        self.canvas.set_zoom(z)
        hb.setValue(int(pos.x() * z / old - vx))
        vb.setValue(int(pos.y() * z / old - vy))

    def view_changed(self, *_):
        self.canvas.opacity = self.sl_op.value() / 100.0
        self.canvas.grid = self.ck_grid.isChecked()
        self.canvas.update()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if not self.cb_zoom.currentData():
            self.apply_zoom()

    # ------------------------------------------------------------------ state
    def update_enabled(self):
        has = self.rgb is not None
        sel = self.current() >= 0
        self.recipe_box.setEnabled(has and sel)
        for w in (self.bt_add, self.bt_save, self.bt_undo, self.bt_redo):
            w.setEnabled(has)
        self.bt_del.setEnabled(has and sel)
        self.bt_clear.setEnabled(has and sel)
        self.sp_solid.setEnabled(self.ck_solid.isChecked())
        self.sp_second.setEnabled(self.ck_second.isChecked())
        own = self.cb_dither.currentData() != "none"
        self.ck_strength.setEnabled(own)
        self.sp_strength.setEnabled(own and self.ck_strength.isChecked())

    def set_dirty(self):
        self.dirty = True
        self.update_title()

    def _title(self):
        t = "VDP Studio · Regions"
        if self.source:
            t += f" · {os.path.basename(self.source)}"
        return t + (" *" if self.dirty else "")

    def update_title(self):
        self.setWindowTitle(self._title())

    def mask(self):
        h, w = self.rgb.shape[:2]
        return np.repeat(np.repeat(self.cells, 8, 0), 8, 1)[:h, :w]

    def save(self):
        if self.rgb is None:
            return False
        rp = md.regions_path_for(self.source)
        try:
            md.save_regions(rp, self.mask(), self.recipes)
        except BaseException as exc:
            QMessageBox.warning(self, "Save", f"Could not save the regions:\n\n{exc}")
            return False
        self.dirty = False
        self.update_title()
        self.lb_saved.setText(f"Saved: {os.path.basename(rp)}, next to the image.\n"
                              "The Sweep uses this file for this image.")
        self.saved.emit(rp)
        return True

    def ask_save(self):
        if not self.dirty:
            return True
        r = QMessageBox.question(
            self, "Regions", "Save the changes to the regions first?",
            QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel, QMessageBox.Save)
        if r == QMessageBox.Save:
            return self.save()
        return r == QMessageBox.Discard

    def closeEvent(self, e):
        if self.ask_save():
            e.accept()
        else:
            e.ignore()


def main():
    ap = argparse.ArgumentParser(description="VDP Studio regions window")
    ap.add_argument("image", nargs="?", default="")
    a = ap.parse_args()
    app = QApplication([sys.argv[0]])
    app.setStyle("Fusion")
    w = RegionsWindow(a.image)
    w.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
