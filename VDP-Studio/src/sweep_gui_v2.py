#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Sweep GUI: palettes, modes, dithering, strengths and two tile budgets.

Run:
    python sweep_gui.py [image]

Everything runs in a worker thread; the log is shown in the window. The
checkboxes are the axes of the grid. If every checkbox is selected, the window
warns about the number of samples and the estimated time before starting.
"""
import argparse
import contextlib
import os
import sys
import traceback

from PIL import Image
from PySide6.QtCore import QObject, QSize, Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QIcon, QPixmap, QTextCursor
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QCheckBox, QColorDialog, QFileDialog, QFrame,
    QGridLayout, QGroupBox, QComboBox, QHBoxLayout, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QMessageBox, QPlainTextEdit, QPushButton, QScrollArea, QSlider,
    QStackedWidget, QTabWidget, QToolButton, QVBoxLayout, QWidget, QSpinBox,
    QDoubleSpinBox,
)

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import md_fundo_sweep_v2 as md  # noqa: E402
from ui_style import SWEEP_STYLE  # noqa: E402

PALETTES = (1, 2, 3, 4)
MODES = ("normal", "shadow", "highlight", "both")
DITHERS = ("none", "ordered2", "ordered4", "ordered8", "floyd", "atkinson", "stucki",
           "halftone", "bluenoise", "riemersma",
           "diagonal4", "horizontal4", "vertical4", "diagonal2", "horizontal2", "vertical2")
PATTERNS = ("diagonal4", "horizontal4", "vertical4", "diagonal2", "horizontal2", "vertical2")
# new dithers start unticked, so the usual sweep keeps its size
DITHERS_OFF = ("ordered2",) + PATTERNS
_PATTERN_TIP = ("Pattern dither: each pixel picks {n} colours, each one the nearest to "
                "the pixel plus part of the error the ones before leave (in linear "
                "light), so together they mix to the pixel. Darkest to lightest, they "
                "fill a 2x2 cell {how}. The strength sets how much error is carried "
                "(35% of it at 25, half at 50, 75% at 75, all of it at 100).")
DITHER_TIPS = {"ordered2": "Bayer 2x2 held at 50%: each colour mixes only with its "
                           "neighbour in lightness, as a fine checkerboard. N colours "
                           "give 2N-1 tones. Made for palettes that climb in lightness "
                           "(ladder palettes, grey mode).",
               "diagonal4": _PATTERN_TIP.format(n=4, how="as a 2x2 Bayer (diagonal)"),
               "horizontal4": _PATTERN_TIP.format(n=4, how="row by row: horizontal lines"),
               "vertical4": _PATTERN_TIP.format(n=4, how="column by column: vertical lines, "
                                                "which a real Mega Drive on composite "
                                                "video blends"),
               "diagonal2": _PATTERN_TIP.format(n=2, how="as a checkerboard"),
               "horizontal2": _PATTERN_TIP.format(n=2, how="as horizontal lines"),
               "vertical2": _PATTERN_TIP.format(n=2, how="as vertical lines, which a real "
                                                "Mega Drive on composite video blends")}
STRENGTHS_DEFAULT = "25, 50, 75"

# v2.22: the Basic mode. Four looks (one dither each), one amount of dots,
# the palette counts, one tile limit and shadow on or off; everything else
# keeps its default (a strip tells when an Advanced setting is in use).
BASIC_LOOKS = (
    ("none", "Flat", "No dots: each pixel takes the nearest colour of its palette.\n"
                     "Clean, flat areas; gradients turn into bands."),
    ("floyd", "Smooth dots", "Error diffusion (Floyd-Steinberg): scattered dots that\n"
                             "mix the colours the palette lacks. The most faithful look."),
    ("diagonal4", "Pattern", "Pattern dots: each 2x2 cell mixes up to 4 colours.\n"
                             "Regular, and it needs\n"
                             "fewer tiles than smooth dots."),
    ("ordered4", "Grid", "Ordered 4x4 (Bayer) dots: a regular grid, the classic\n"
                         "console look."),
)
BASIC_PALETTES = ("2", "4")
BASIC_DITHERS = ("none", "floyd")
BASIC_AMOUNT = 50


class Section(QWidget):
    """v2.22: a part of the Advanced mode that opens and closes."""

    def __init__(self, title, summary="", open_=False, parent=None):
        super().__init__(parent)
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        line = QFrame()
        line.setObjectName("line")
        v.addWidget(line)
        h = QHBoxLayout()
        self.bt = QToolButton()
        self.bt.setObjectName("sec")
        self.bt.setText(title)
        self.bt.setCheckable(True)
        self.bt.setChecked(open_)
        self.bt.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.bt.setCursor(Qt.PointingHandCursor)
        h.addWidget(self.bt)
        self.lb = QLabel(summary)
        self.lb.setObjectName("hint")
        self.lb.setCursor(Qt.PointingHandCursor)
        self.lb.mousePressEvent = lambda e: self.bt.toggle()
        h.addWidget(self.lb, 1)
        v.addLayout(h)
        self.body = QWidget()
        self.lay = QVBoxLayout(self.body)
        self.lay.setContentsMargins(20, 2, 4, 10)
        v.addWidget(self.body)
        self.bt.toggled.connect(self._toggle)
        self._toggle(open_)

    def _toggle(self, on):
        self.bt.setArrowType(Qt.DownArrow if on else Qt.RightArrow)
        self.body.setVisible(on)


class ResizeBox(QWidget):
    """v2.12: resize of the source. Width and height in px (0 = auto); with
    "keep aspect ratio" only one side is typed and the other follows it.
    value() is the core's text ('none', '400x', 'x300', '400x300')."""
    changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.src_w = self.src_h = 0
        self._busy = False
        g = QGridLayout(self)
        g.setContentsMargins(0, 0, 0, 0)
        self.ck_on = QCheckBox("resize the image")
        g.addWidget(self.ck_on, 0, 0, 1, 2)
        self.sp_w = QSpinBox()
        self.sp_h = QSpinBox()
        for sp, tip in ((self.sp_w, "width in pixels"), (self.sp_h, "height in pixels")):
            sp.setRange(0, md.RESIZE_MAX)
            sp.setSingleStep(8)
            sp.setSpecialValueText("auto")
            sp.setSuffix(" px")
            sp.setToolTip(tip + " (auto = follows the aspect ratio)")
        g.addWidget(QLabel("width"), 1, 0)
        g.addWidget(self.sp_w, 1, 1)
        g.addWidget(QLabel("height"), 2, 0)
        g.addWidget(self.sp_h, 2, 1)
        self.ck_keep = QCheckBox("keep aspect ratio")
        self.ck_keep.setToolTip("Type only the width or only the height; "
                                "the other side follows the picture.")
        self.ck_keep.setChecked(True)
        g.addWidget(self.ck_keep, 3, 0, 1, 2)
        g.addWidget(QLabel("method"), 4, 0)
        self.cb_method = QComboBox()
        for text, key, tip in (
                ("nearest neighbor", "nearest",
                 "Copies the nearest pixel: sharp, adds no colour (pixel art)."),
                ("bilinear", "bilinear", "Averages 2x2 pixels: smooth."),
                ("bicubic", "bicubic", "Smooth, a little sharper than bilinear."),
                ("lanczos", "lanczos", "The sharpest of the smooth ones."),
                ("area (box)", "area", "Averages every pixel it covers: "
                                       "best to shrink a photo or a painting.")):
            self.cb_method.addItem(text, key)
            self.cb_method.setItemData(self.cb_method.count() - 1, tip, Qt.ToolTipRole)
        self.cb_method.setToolTip("nearest adds no colour; the others are smoother "
                                  "but add in-between colours the palette has to absorb")
        g.addWidget(self.cb_method, 4, 1)
        g.setColumnStretch(1, 1)
        self.lb_size = QLabel("")
        self.lb_size.setStyleSheet("color:#8a8")
        g.addWidget(self.lb_size, 5, 0, 1, 2)
        self.ck_on.toggled.connect(self._update)
        self.ck_keep.toggled.connect(self._keep_toggled)
        self.sp_w.valueChanged.connect(lambda v: self._side(self.sp_h, v))
        self.sp_h.valueChanged.connect(lambda v: self._side(self.sp_w, v))
        self.cb_method.currentIndexChanged.connect(self._update)
        self._update()

    def _side(self, other, v):
        # keep aspect ratio: a typed side makes the other one "auto"
        if not self._busy and v and self.ck_keep.isChecked() and other.value():
            self._busy = True
            other.setValue(0)
            self._busy = False
        self._update()

    def _keep_toggled(self, on):
        if on and self.sp_w.value() and self.sp_h.value():
            self._busy = True
            self.sp_h.setValue(0)
            self._busy = False
        self._update()

    def set_size(self, w, h, on=True):
        self._busy = True
        self.ck_on.setChecked(on)
        if w and h:
            self.ck_keep.setChecked(False)
        self.sp_w.setValue(w or 0)
        self.sp_h.setValue(h or 0)
        self._busy = False
        self._update()

    def set_source_size(self, w, h):
        # only the label changes: no "changed" signal (the sweep window would
        # measure the picture again and again)
        self.src_w, self.src_h = w or 0, h or 0
        busy, self._busy = self._busy, True
        self._update()
        self._busy = busy

    MIN_SIDE = 8

    def _sides(self):
        # a side under 8 px is not a size yet (the first digit of "320"):
        # it counts as auto until the number is complete
        w, h = self.sp_w.value(), self.sp_h.value()
        return (w if w >= self.MIN_SIDE else 0), (h if h >= self.MIN_SIDE else 0)

    def value(self):
        w, h = self._sides()
        if not self.ck_on.isChecked() or (not w and not h):
            return "none"
        return f"{w or ''}x{h or ''}"

    def method(self):
        return self.cb_method.currentData() or "nearest"

    def set_method(self, m):
        i = self.cb_method.findData(m)
        if i >= 0:
            self.cb_method.setCurrentIndex(i)

    def _update(self, *_):
        on = self.ck_on.isChecked()
        for wdg in (self.sp_w, self.sp_h, self.ck_keep, self.cb_method):
            wdg.setEnabled(on)
        v = self.value()
        short = any(0 < s.value() < self.MIN_SIDE for s in (self.sp_w, self.sp_h))
        try:
            if not on:
                self.lb_size.setText("the image keeps its size")
            elif short:
                self.lb_size.setText(f"each side needs at least {self.MIN_SIDE} px")
            elif v == "none":
                self.lb_size.setText("type a width or a height")
            elif self.src_w and self.src_h:
                nw, nh = md.resize_size(self.src_w, self.src_h, v)
                self.lb_size.setText(f"{self.src_w}x{self.src_h} -> {nw}x{nh} px")
            else:
                self.lb_size.setText("")
        except BaseException as exc:      # never close the window over a label
            self.lb_size.setText(f"invalid size: {exc}")
        if not self._busy:
            self.changed.emit()


class _Stream(QObject):
    text = Signal(str)

    def write(self, s):
        if s:
            self.text.emit(str(s))
        return len(s)

    def flush(self):
        pass

    def isatty(self):
        return False


class _Worker(QThread):
    log = Signal(str)
    done = Signal(bool, str)

    def __init__(self, args, job=None):
        super().__init__()
        self.args = args
        # job: a callable returning the text handed to done (default: the sweep)
        self.job = job

    def run(self):
        stream = _Stream()
        stream.text.connect(self.log)
        try:
            with contextlib.redirect_stdout(stream), \
                    contextlib.redirect_stderr(stream):
                if self.job is not None:
                    out = self.job()
                else:
                    md.cmd_sweep(self.args)
                    out = getattr(self.args, "actual_out", "")
            self.done.emit(True, out)
        except BaseException as exc:
            self.log.emit("".join(traceback.format_exception(
                type(exc), exc, exc.__traceback__)))
            self.done.emit(False, str(exc))


class SweepWindow(QWidget):
    def __init__(self, source=""):
        super().__init__()
        self.setWindowTitle("VDP Studio · Sweep")
        self.resize(1180, 980)
        self.setAcceptDrops(True)
        self.source = ""
        self.width = 0
        self.height = 0
        self.actual_out = ""
        self.worker = None

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 10, 14, 10)
        root.setSpacing(8)
        self.setStyleSheet(SWEEP_STYLE)
        self._sync = False

        # v2.22: a header with the Basic / Advanced switch, the picture on the
        # left, the settings on the right, then the footer and the results
        head = QHBoxLayout()
        tl = QLabel("Background converter")
        tl.setObjectName("title")
        head.addWidget(tl)
        head.addStretch(1)
        self.bt_basic = QPushButton("Basic")
        self.bt_adv = QPushButton("Advanced")
        self.bt_basic.setToolTip("The few choices that change the picture most; "
                                 "everything else keeps its default.")
        self.bt_adv.setToolTip("Every control of the sweep, in parts that open and close.")
        self.seg = QButtonGroup(self)
        self.seg.setExclusive(True)
        for i, b in enumerate((self.bt_basic, self.bt_adv)):
            b.setObjectName("seg")
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            self.seg.addButton(b, i)
            head.addWidget(b)
        self.bt_basic.setChecked(True)
        self.seg.idClicked.connect(self.set_mode)
        root.addLayout(head)

        body = QHBoxLayout()
        body.setSpacing(12)
        card_w = QFrame()
        card_w.setObjectName("card")
        card_w.setFixedWidth(262)
        card = QVBoxLayout(card_w)
        card.setContentsMargins(12, 12, 12, 12)
        self.bt_drop = QPushButton()
        self.bt_drop.setObjectName("drop")
        self.bt_drop.setMinimumHeight(176)
        self.bt_drop.setIconSize(QSize(226, 160))
        self.bt_drop.setCursor(Qt.PointingHandCursor)
        self.bt_drop.setToolTip("Drop an image anywhere on this window, or click to browse.")
        self.bt_drop.clicked.connect(self.browse_source)
        card.addWidget(self.bt_drop)
        self.lb_src = QLabel("")
        self.lb_src.setWordWrap(True)
        card.addWidget(self.lb_src)
        card.addSpacing(6)
        rg = QHBoxLayout()
        bt_mark = QPushButton("Mark regions…")
        bt_mark.setToolTip("Paint parts of the picture (the sky, the ground, a building)\n"
                           "to convert them with their own dither and shadow rule.")
        bt_mark.clicked.connect(self.open_regions)
        rg.addWidget(bt_mark, 1)
        self.bt_regoff = QPushButton("Don't use")
        self.bt_regoff.setToolTip("Do not use the regions in this sweep (the file stays)")
        self.bt_regoff.clicked.connect(lambda: self.ed_regions.setText(""))
        rg.addWidget(self.bt_regoff)
        card.addLayout(rg)
        self.lb_reg = QLabel("")
        self.lb_reg.setObjectName("hint")
        self.lb_reg.setWordWrap(True)
        card.addWidget(self.lb_reg)
        card.addStretch(1)
        body.addWidget(card_w)
        self.stack = QStackedWidget()
        self.page_basic = QWidget()
        self.stack.addWidget(self.page_basic)
        adv_scroll = QScrollArea()
        adv_scroll.setWidgetResizable(True)
        adv_scroll.setFrameShape(QFrame.NoFrame)
        adv = QWidget()
        adv_l = QVBoxLayout(adv)
        adv_l.setContentsMargins(0, 0, 8, 0)
        adv_l.setSpacing(0)
        sec_axes = Section("Palettes, modes and dithering",
                           "the axes of the grid: one row or column each", True)
        sec_tiles = Section("Tiles and screen",
                            "tile limits · view height · scroll margin", True)
        sec_colour = Section("Colours and palette",
                             "palette file · brightness · fine search · colour measure · "
                             "colour weight · solid vs dots · grey")
        sec_shadow = Section("Shadow and planes",
                             "uniformity · second plane · shadow borders and contours")
        sec_image = Section("Image", "resize · backdrop · over 512 px · padding · "
                                     "transparency")
        sec_files = Section("Files", "source path · regions file · output folder")
        sec_run = Section("Run", "palette dithering · CPU · variations · seed · "
                                 "full PNGs · export every result")
        self.sections = (sec_axes, sec_tiles, sec_colour, sec_shadow, sec_image,
                         sec_files, sec_run)
        for sec in self.sections:
            adv_l.addWidget(sec)
        adv_l.addStretch(1)
        adv_scroll.setWidget(adv)
        self.stack.addWidget(adv_scroll)
        body.addWidget(self.stack, 1)
        root.addLayout(body, 5)

        src_row = QHBoxLayout()
        src_row.addWidget(QLabel("Source image:"))
        self.ed_source = QLineEdit()
        self.ed_source.setPlaceholderText("drop/select an image")
        self.ed_source.setAcceptDrops(False)
        self.ed_source.textChanged.connect(self.source_changed)
        src_row.addWidget(self.ed_source, 1)
        bt_src = QPushButton("Browse…")
        bt_src.clicked.connect(self.browse_source)
        src_row.addWidget(bt_src)
        sec_files.lay.addLayout(src_row)

        # v2.18: regions marked in the Regions window (<image>.regions.json)
        reg_row = QHBoxLayout()
        reg_row.addWidget(QLabel("Regions:"))
        self.ed_regions = QLineEdit()
        self.ed_regions.setPlaceholderText(
            "blank = the whole picture follows the sweep · "
            "\"Mark regions…\" paints parts with their own dither and shadow rule")
        self.ed_regions.setAcceptDrops(False)
        self.ed_regions.textChanged.connect(self._update_reg)
        self.ed_regions.setToolTip(
            "Parts of the picture marked in the Regions window (the sky, the ground,\n"
            "a building), each with its own dither, dots, solid vs dots and shadow\n"
            "rule. The rest of the picture follows the options below. The file is\n"
            "<image>.regions.json, next to the image, and is filled in by itself.")
        reg_row.addWidget(self.ed_regions, 1)
        bt_reg = QPushButton("Mark regions…")
        bt_reg.clicked.connect(self.open_regions)
        reg_row.addWidget(bt_reg)
        bt_regx = QPushButton("Clear")
        bt_regx.setToolTip("Do not use the regions in this sweep (the file stays)")
        bt_regx.clicked.connect(lambda: self.ed_regions.setText(""))
        reg_row.addWidget(bt_regx)
        sec_files.lay.addLayout(reg_row)
        self.regions_win = None

        out_row = QHBoxLayout()
        out_row.addWidget(QLabel("Output folder:"))
        self.ed_out = QLineEdit()
        self.ed_out.setPlaceholderText("blank = sweep_<image> in the current folder")
        self.ed_out.setAcceptDrops(False)
        out_row.addWidget(self.ed_out, 1)
        bt_out = QPushButton("Browse…")
        bt_out.clicked.connect(self.browse_out)
        out_row.addWidget(bt_out)
        sec_files.lay.addLayout(out_row)

        # v2.12: optional resize of the source before the sweep
        rsg = QGroupBox("Resize the source first (optional)")
        rl = QHBoxLayout(rsg)
        self.rs = ResizeBox()
        rl.addWidget(self.rs)
        sec_image.lay.addWidget(rsg)
        self._rs_timer = QTimer(self)
        self._rs_timer.setSingleShot(True)
        self._rs_timer.setInterval(500)
        self._rs_timer.timeout.connect(self.source_changed)
        self.rs.changed.connect(self._rs_timer.start)

        # v2.13: fixed palettes from a file, and the brightness gain
        cg = QWidget()
        cl = QVBoxLayout(cg)
        cl.setContentsMargins(0, 0, 0, 0)
        pr = QHBoxLayout()
        pr.addWidget(QLabel("Palette file:"))
        self.ed_palfile = QLineEdit()
        self.ed_palfile.setPlaceholderText(
            "blank = the tool makes the palettes · .pal or .png; several files with ;")
        self.ed_palfile.setAcceptDrops(False)
        self.ed_palfile.setToolTip(
            "Use these colours instead of making new palettes.\n"
            "Every 16 colours of the file make one palette (up to 4, 64 colours).\n"
            "In a block of 16, colour 0 is the backdrop slot: the sweep's backdrop\n"
            "goes there. A file with 15 colours or fewer has only colours.\n"
            "Several files (one palette each): separate them with ;")
        self.ed_palfile.textChanged.connect(self.palfile_changed)
        pr.addWidget(self.ed_palfile, 1)
        bt_pal = QPushButton("Browse…")
        bt_pal.clicked.connect(self.browse_palfile)
        pr.addWidget(bt_pal)
        bt_palx = QPushButton("Clear")
        bt_palx.clicked.connect(lambda: self.ed_palfile.setText(""))
        pr.addWidget(bt_palx)
        cl.addLayout(pr)
        self.lb_pal = QLabel("")
        self.lb_pal.setWordWrap(True)
        cl.addWidget(self.lb_pal)
        gr = QHBoxLayout()
        gr.addWidget(QLabel("Brightness gain:"))
        self.ck_gain = QCheckBox("auto")
        self.ck_gain.setChecked(True)
        self.ck_gain.setToolTip("auto: brightens the picture until its brightest "
                                "pixels reach about 230 (never darkens).\n"
                                "Untick to type the gain; 1.00 = no change.")
        gr.addWidget(self.ck_gain)
        self.sp_gain = QDoubleSpinBox()
        self.sp_gain.setRange(0.2, 4.0)
        self.sp_gain.setSingleStep(0.05)
        self.sp_gain.setDecimals(2)
        self.sp_gain.setPrefix("x")
        self.sp_gain.setValue(1.0)
        self.sp_gain.setEnabled(False)
        self.ck_gain.toggled.connect(lambda s: self.sp_gain.setEnabled(not s))
        gr.addWidget(self.sp_gain)
        self.lb_autogain = QLabel("")
        gr.addWidget(self.lb_autogain)
        gr.addStretch(1)
        cl.addLayout(gr)
        gr = QHBoxLayout()
        gr.addWidget(QLabel("Brightness offset:"))
        self.sp_bright = QDoubleSpinBox()
        self.sp_bright.setRange(-100, 100)
        self.sp_bright.setSingleStep(1)
        self.sp_bright.setDecimals(0)
        self.sp_bright.setToolTip("Added to every R, G and B value after the gain "
                                  "(0 = no change).")
        gr.addWidget(self.sp_bright)
        gr.addSpacing(16)
        # v2.19: the palettes go on colour by colour
        self.ck_fine = QCheckBox("Fine palette search (slower, closer colours)")
        self.ck_fine.setToolTip(
            "After the usual palettes, goes on trying: moves one colour between\n"
            "palettes, or drops one for another of the picture, hundreds of times,\n"
            "and keeps what brings the picture closer. With dots it also looks for\n"
            "stronger colours, which dots mix better. The usual palettes stay when\n"
            "nothing is better.\n"
            "Takes about 10 s to 2 min more for each set of palettes (more palettes\n"
            "and dithers = longer; the estimate below counts it).\n"
            "The second plane always uses its own fine search. A palette file is\n"
            "never changed.")
        self.ck_fine.toggled.connect(lambda *_: self.update_projection())
        gr.addWidget(self.ck_fine)
        gr.addStretch(1)
        cl.addLayout(gr)
        # v2.21: one column per colour measure (Lab and each set of RGB weights)
        mr = QHBoxLayout()
        mr.addWidget(QLabel("Colour measure (one column each):"))
        self.ck_lab = QCheckBox("Lab")
        self.ck_lab.setChecked(True)
        self.ck_lab.setToolTip(
            "Lab measures colours the way the eye sees lightness and hue (the\n"
            "usual measure; the colour weight below applies to it).")
        self.ck_lab.toggled.connect(lambda *_: self.update_projection())
        mr.addWidget(self.ck_lab)
        mr.addSpacing(12)
        mr.addWidget(QLabel("RGB weights:"))
        self.ed_rgbw = QLineEdit("")
        self.ed_rgbw.setMaximumWidth(220)
        self.ed_rgbw.setPlaceholderText("2-4-1; 3-6-1")
        self.ed_rgbw.setToolTip(
            "Measures colours as red, green and blue with these weights instead\n"
            "of Lab. Each set is red-green-blue, separated by ; or , (2-4-1; 3-6-1).\n"
            "With 2-4-1, green, nearly the lightness, counts most, and a shift\n"
            "between red and green still costs.\n"
            "Only the ratio counts: 2-4-1 and 4-8-2 give the same result.\n"
            "More green favours lightness and shading; more blue cares more about\n"
            "skies. The colour weight and grey mode do not apply to these columns.\n"
            "Empty = Lab only.")
        self.ed_rgbw.textChanged.connect(lambda *_: self.update_projection())
        mr.addWidget(self.ed_rgbw)
        mr.addStretch(1)
        cl.addLayout(mr)
        gr = QHBoxLayout()
        gr.addWidget(QLabel("Colour weight vs lightness:"))
        self.sp_cweight = QSpinBox()
        self.sp_cweight.setRange(0, 100)
        self.sp_cweight.setSingleStep(5)
        self.sp_cweight.setValue(100)
        self.sp_cweight.setSuffix(" %")
        self.sp_cweight.setToolTip(
            "How much a difference of colour counts against a difference of\n"
            "lightness, in every colour comparison of the conversion.\n"
            "100% = normal, 0% = lightness only. Lower (40% is a good start)\n"
            "lets slightly tinted colours of the right lightness in: smoother\n"
            "tones, fewer dots, a little tint that the neighbours cancel.")
        gr.addWidget(self.sp_cweight)
        gr.addWidget(QLabel("(100% = normal)"))
        gr.addSpacing(16)
        gr.addWidget(QLabel("Solid vs dots:"))
        self.sp_solid = QSpinBox()
        self.sp_solid.setRange(0, 100)
        self.sp_solid.setSingleStep(5)
        self.sp_solid.setValue(50)
        self.sp_solid.setSuffix(" %")
        self.sp_solid.setToolTip(
            "Dots against solid colour, for every dither (ordered and diffusion).\n"
            "50% = normal (the strength preset as it is). Higher: a dither must win\n"
            "by more before it draws dots, and the diffusions spread less error\n"
            "(smoother, flatter). Lower: dithers more readily (more tones, more\n"
            "grain). The palette of each tile follows the same preference.")
        gr.addWidget(self.sp_solid)
        gr.addWidget(QLabel("(50% = normal)"))
        gr.addSpacing(16)
        self.ck_grey = QCheckBox("Grey mode (monochrome filter)")
        self.ck_grey.setToolTip(
            "Every colour counts only as the grey a monochrome filter shows:\n"
            "the MD levels as BlastEm outputs them, weighted by Rec.601\n"
            "(0.299 R + 0.587 G + 0.114 B). Any colour of the right grey will\n"
            "do, so the result looks odd in colour: view it through the filter.\n"
            "Pairs well with a palette file that climbs in grey.")
        self.ck_grey.toggled.connect(lambda s: self.sp_cweight.setEnabled(not s))
        gr.addWidget(self.ck_grey)
        gr.addStretch(1)
        cl.addLayout(gr)
        sec_colour.lay.addWidget(cg)
        cl = sec_shadow.lay
        # v2.17: uniformity between normal and shadow tiles
        gr = QHBoxLayout()
        gr.addWidget(QLabel("Normal/shadow uniformity:"))
        self.ed_uniform = QLineEdit("0")
        self.ed_uniform.setMaximumWidth(120)
        self.ed_uniform.setPlaceholderText("0 or 0, 50, 100")
        self.ed_uniform.setToolTip(
            "With shadow: one piece of the drawing that crosses normal and shadow\n"
            "tiles comes out in two colours, one on each side. Higher gives up\n"
            "some fidelity for one colour on both sides: every source colour\n"
            "shown in both states takes the colour of the state that shows most\n"
            "of it, and the tiles move whole to that state when they can.\n"
            "0% = off. One value, or a list in % (0, 50, 100):\n"
            "one column each. Only the shadow rows change. Each card shows the\n"
            "normal/shadow jump: dE between the two sides of one source colour.")
        self.ed_uniform.textChanged.connect(lambda *_: self.update_projection())
        gr.addWidget(self.ed_uniform)
        gr.addWidget(QLabel("%"))
        gr.addSpacing(12)
        # v2.19: plane A over plane B, two palettes on one tile
        gr.addWidget(QLabel("Second plane:"))
        self.ed_second = QLineEdit("0")
        self.ed_second.setMaximumWidth(120)
        self.ed_second.setPlaceholderText("0 or 0, 50")
        self.ed_second.setToolTip(
            "Two palettes on one tile: plane A goes over plane B, and where plane A\n"
            "is transparent plane B shows. Higher uses the second plane on more\n"
            "tiles; 50% is a good start. Needs 2 palettes or more.\n"
            "0% = off. One value, or a list in % (0, 50): one column each.\n"
            "The cost: more tiles in video memory (each card tells how many), no\n"
            "parallax, and both planes must scroll together. Best for still screens.\n"
            "A typed tile cap counts the tiles of both planes; with an automatic one\n"
            "the front plane takes what the video memory still holds. A tight cap may\n"
            "look worse than one plane: compare with 0.\n"
            "Exports a second image, <name>_front.")
        self.ed_second.textChanged.connect(lambda *_: self.update_projection())
        gr.addWidget(self.ed_second)
        gr.addWidget(QLabel("%  (0 = off; a list like 0, 50 makes one column each)"))
        gr.addStretch(1)
        cl.addLayout(gr)
        self.fixed_n = 0

        # the four axes in one row (dithering in 3 columns) so the window
        # fits a 1080p screen
        axes = QGridLayout()
        self.cb_palettes = self._group("Palettes", [str(p) for p in PALETTES],
                                       axes, 0, 0)
        self.cb_modes = self._group("Modes", MODES, axes, 0, 1)
        self.cb_dithers = self._group("Dithering", DITHERS, axes, 0, 2, ncols=3,
                                       off=DITHERS_OFF, tips=DITHER_TIPS)
        sbox = QGroupBox("Dither strength (%)")
        sl = QVBoxLayout(sbox)
        self.ed_strengths = QLineEdit(STRENGTHS_DEFAULT)
        self.ed_strengths.setMaximumWidth(140)
        self.ed_strengths.setPlaceholderText("25, 50, 75")
        tip = ("A list of percentages, 0 to 100, one column each (25, 50, 75).\n"
               "0 = no dots (each pixel takes the nearest colour).\n"
               "50 = medium.\n"
               "100 = most dots.\n"
               "Every value in between works (40, 62.5...). Ignored by 'none'.")
        self.ed_strengths.setToolTip(tip)
        self.ed_strengths.textChanged.connect(lambda *_: self.update_projection())
        sl.addWidget(self.ed_strengths)
        hint = QLabel("0 = no dots\n25 = few dots\n50 = medium\n75 = many dots\n"
                      "100 = most dots")
        hint.setToolTip(tip)
        hint.setStyleSheet("color:#999")
        sl.addWidget(hint)
        sl.addStretch(1)
        axes.addWidget(sbox, 0, 3)
        axes.setColumnStretch(2, 1)
        sec_axes.lay.addLayout(axes)

        budget = QGroupBox("Max tiles per view (static image: total tiles)")
        bl = QHBoxLayout(budget)
        bl.addWidget(QLabel("Option 1:"))
        self.ed_t1 = QLineEdit()
        self.ed_t1.setPlaceholderText("auto: max of the view")
        self.ed_t1.setToolTip("A number, blank = the most tiles the busiest view needs\n"
                              "(with the 75% one beside it), or max = that one alone.")
        self.ed_t1.textChanged.connect(self.update_projection)
        bl.addWidget(self.ed_t1, 1)
        bl.addWidget(QLabel("Option 2:"))
        self.ed_t2 = QLineEdit()
        self.ed_t2.setPlaceholderText("auto: 75% of the max")
        self.ed_t2.textChanged.connect(self.update_projection)
        bl.addWidget(self.ed_t2, 1)
        bl.addWidget(QLabel("view height"))
        self.cb_view = QComboBox()
        self.cb_view.addItems(["224 (NTSC)", "240 (PAL)"])
        self.cb_view.currentIndexChanged.connect(self.source_changed)
        bl.addWidget(self.cb_view)
        self.ck_margin = QCheckBox("scroll margin")
        self.ck_margin.setToolTip(
            "Count one more tile row and column in every view: a game that\n"
            "scrolls pixel by pixel shows part of 41 columns and 29 (NTSC) or\n"
            "31 (PAL) rows at once, and all of them must be in VRAM.\n"
            "Only on an axis longer than the view (a 320 px wide image\n"
            "gets only the extra row).")
        self.ck_margin.toggled.connect(self.source_changed)
        bl.addWidget(self.ck_margin)
        # v2.16: where the cap applies (was the Background tool's option)
        bl.addWidget(QLabel("cap applies to"))
        self.cb_scope = QComboBox()
        self.cb_scope.addItem("auto", "auto")
        self.cb_scope.addItem("whole image", "image")
        self.cb_scope.addItem("each view", "view")
        self.cb_scope.setToolTip(
            "auto: each view when the image pans, the whole image otherwise.\n"
            "whole image: the tile cap counts every tile of the picture once.\n"
            "each view: no 320x224 (or 240) window at any camera position may\n"
            "pass the cap; the image as a whole may hold more (streaming).")
        bl.addWidget(self.cb_scope)
        sec_tiles.lay.addWidget(budget)

        # v2.16: the Background tool's options, so the sweep does it all
        r1 = QHBoxLayout()
        r1.addWidget(QLabel("Backdrop (index 0):"))
        self.cb_backdrop = QComboBox()
        self.cb_backdrop.addItems(["from border", "fixed colour"])
        self.cb_backdrop.setToolTip(
            "Index 0 of every palette: the colour the VDP shows behind the plane.\n"
            "from border = the colour around the picture (and its pixels become\n"
            "holes when it really is a background); fixed colour = the one you pick,\n"
            "and its pixels are always holes.")
        r1.addWidget(self.cb_backdrop)
        self.bt_backdrop = self._color_button("101820")
        self.bt_backdrop.setEnabled(False)
        self.cb_backdrop.currentIndexChanged.connect(
            lambda i: self.bt_backdrop.setEnabled(i == 1))
        r1.addWidget(self.bt_backdrop)
        r1.addSpacing(16)
        r1.addWidget(QLabel("Over 512 px:"))
        self.cb_over = QComboBox()
        self.cb_over.addItem("keep", "none")
        self.cb_over.addItem("shrink to fit", "resize")
        self.cb_over.addItem("split", "split")
        self.cb_over.setToolTip(
            "A plane holds at most 512x512 px.\n"
            "keep: the size stays, the ROM has to deal with it (streaming).\n"
            "shrink to fit: the picture is resized to fit 512.\n"
            "split: the fewest pieces that fit, as even as they can be; one sweep\n"
            "per piece, each in its own folder (split.html lists them). Gain,\n"
            "backdrop and transparency come from the whole image.")
        self.cb_over.currentIndexChanged.connect(self.update_projection)
        r1.addWidget(self.cb_over)
        r1.addStretch(1)
        sec_image.lay.addLayout(r1)
        r1 = QHBoxLayout()
        self.ck_pad = QCheckBox("pad to multiples of 8 with")
        self.ck_pad.setChecked(True)
        self.ck_pad.setToolTip("Missing rows and columns are added on the bottom and\n"
                               "right border, never inside the art. Unticked, the\n"
                               "image must already have sides in multiples of 8.")
        r1.addWidget(self.ck_pad)
        self.bt_pad = self._color_button("FFFFFF")
        self.ck_pad.toggled.connect(self.bt_pad.setEnabled)
        r1.addWidget(self.bt_pad)
        r1.addSpacing(16)
        r1.addWidget(QLabel("Behind transparent pixels:"))
        self.bt_bg = self._color_button("FFFFFF")
        self.bt_bg.setToolTip("An alpha channel is composited on this colour.")
        r1.addWidget(self.bt_bg)
        r1.addStretch(1)
        sec_image.lay.addLayout(r1)

        pl = QHBoxLayout()
        pl.addWidget(QLabel("Palette optimized with:"))
        self.cb_paldith = QComboBox()
        self.cb_paldith.addItem("each variant's own dithering (best, slower)", "same")
        self.cb_paldith.addItem("no dithering, one palette for all (faster)", "none")
        self.cb_paldith.currentIndexChanged.connect(self.update_projection)
        pl.addWidget(self.cb_paldith, 1)
        pl.addWidget(QLabel("CPU processes:"))
        self.sp_workers = QSpinBox()
        self.sp_workers.setRange(0, max(1, os.cpu_count() or 1))
        self.sp_workers.setSpecialValueText("auto")
        self.sp_workers.setToolTip("How many variants are computed at the same time. "
                                   "auto = cores - 1, limited by the free memory "
                                   "(about 1.5 GB per process on a big image).")
        pl.addWidget(self.sp_workers)
        pl.addSpacing(12)
        pl.addWidget(QLabel("Variations:"))
        self.sp_var = QSpinBox()
        self.sp_var.setRange(1, 50)
        self.sp_var.setValue(1)
        self.sp_var.setToolTip(
            "Run every combination this many times, each with its own seed\n"
            "(the first seed, then +1, +2, ...). The seed changes where the\n"
            "palette search starts (and, with the cap on the whole image, which\n"
            "tiles are merged), so each variation is a different take on the\n"
            "same task. The same seed always gives the same result.")
        self.sp_var.valueChanged.connect(self.update_projection)
        pl.addWidget(self.sp_var)
        pl.addSpacing(12)
        pl.addWidget(QLabel("First seed:"))
        self.sp_seed = QSpinBox()
        self.sp_seed.setRange(0, 999999)
        self.sp_seed.setValue(0)
        self.sp_seed.setToolTip(
            "The seed of the first variation (0 = default). With 1 variation,\n"
            "only this seed runs: type 9 to get seed 9 again. With N variations,\n"
            "the seeds are this one and the next N - 1.\n"
            "With a palette file the seed matters only when the tile cap applies\n"
            "to the whole image and the image is over it.")
        self.sp_seed.valueChanged.connect(self.update_projection)
        pl.addWidget(self.sp_seed)
        sec_run.lay.addLayout(pl)

        ck = QGridLayout()
        ck.setVerticalSpacing(2)
        self.ck_full = QCheckBox("Save full-size PNGs (for scrollable previews)")
        self.ck_full.setToolTip("Save full-size PNGs: needed for scrollable full-size "
                                "previews in the gallery.")
        self.ck_full.setChecked(True)
        self.ck_full.stateChanged.connect(self.update_projection)
        ck.addWidget(self.ck_full, 0, 0)
        self.ck_export = QCheckBox("Export EVERY variant now (.pal, map, PNG, .res)")
        self.ck_export.setToolTip(
            "Export the palette (.pal), map (JSON), indexed PNG and .res of EVERY\n"
            "variant now. To export just one later, use the box at the bottom.")
        ck.addWidget(self.ck_export, 0, 1)
        self.ck_clean = QCheckBox("Shadow: clean borders of flat dark areas")
        self.ck_clean.setToolTip("Shadow: clean the border of flat dark areas (one solid "
                                 "colour, no dotted halo).")
        self.ck_clean.setChecked(True)
        sec_shadow.lay.addWidget(self.ck_clean)
        self.ck_contour = QCheckBox("Shadow: keep contours (contour before colour)")
        self.ck_contour.setToolTip(
            "Shadow: keep contours. Doors and windows are not split between normal\n"
            "and shadow tiles; contour before colour.")
        self.ck_contour.setChecked(True)
        sec_shadow.lay.addWidget(self.ck_contour)
        ck.setColumnStretch(2, 1)
        sec_run.lay.addLayout(ck)

        foot_w = QFrame()
        foot_w.setObjectName("foot")
        foot = QVBoxLayout(foot_w)
        foot.setContentsMargins(12, 8, 12, 8)
        foot.setSpacing(4)
        self.lb_info = QLabel("Select the axes; the grid is generated in one run.")
        self.lb_info.setWordWrap(True)
        self.lb_info.setObjectName("hint")
        foot.addWidget(self.lb_info)
        self.lb_warn = QLabel("")
        self.lb_warn.setWordWrap(True)
        self.lb_warn.setStyleSheet("color:#ff7a7a;font-weight:bold")
        foot.addWidget(self.lb_warn)
        bt_row = QHBoxLayout()
        self.lb_short = QLabel("")
        self.lb_short.setStyleSheet("font-size:11pt;color:#ffffff")
        bt_row.addWidget(self.lb_short, 1)
        self.bt_open = QPushButton("Open full gallery")
        self.bt_open.setEnabled(False)
        self.bt_open.setToolTip("The HTML page of the sweep: every result side by side, "
                                "full size, with its numbers.")
        self.bt_open.clicked.connect(self.open_gallery)
        bt_row.addWidget(self.bt_open)
        self.bt_run = QPushButton("Generate")
        self.bt_run.setObjectName("primary")
        self.bt_run.setDefault(True)
        self.bt_run.setCursor(Qt.PointingHandCursor)
        self.bt_run.clicked.connect(self.generate)
        bt_row.addWidget(self.bt_run)
        foot.addLayout(bt_row)
        root.addWidget(foot_w)

        # v2.11: the files (.pal, map, .res) of ONE variant, picked after the
        # sweep, instead of exporting every variant
        exp = QGroupBox("Export the picked result (palette .pal, map, .res, indexed PNG)")
        el = QVBoxLayout(exp)
        er = QHBoxLayout()
        er.addWidget(QLabel("Sweep folder:"))
        self.ed_sweep = QLineEdit()
        self.ed_sweep.setPlaceholderText("filled after a sweep, or browse an older sweep folder")
        self.ed_sweep.setAcceptDrops(False)
        self.ed_sweep.textChanged.connect(self.load_variants)
        er.addWidget(self.ed_sweep, 2)
        bt_sw = QPushButton("Browse…")
        bt_sw.clicked.connect(self.browse_sweep)
        er.addWidget(bt_sw)
        nr = er
        nr.addSpacing(12)
        nr.addWidget(QLabel("Name:"))
        self.ed_name = QLineEdit()
        self.ed_name.setPlaceholderText("blank = image name")
        self.ed_name.setToolTip("Name of the .res, palettes, map and indexed PNG\n"
                                "(letters, digits and _ ; used in the C code).")
        nr.addWidget(self.ed_name, 1)
        nr.addWidget(QLabel("res folder:"))
        self.ed_res = QLineEdit()
        self.ed_res.setPlaceholderText("blank = inside the sweep folder")
        self.ed_res.setToolTip("Where the .res and its files go, such as the res folder\n"
                               "of your project. Files of the same name there are\n"
                               "replaced.")
        self.ed_res.setAcceptDrops(False)
        nr.addWidget(self.ed_res, 2)
        bt_res = QPushButton("Browse…")
        bt_res.clicked.connect(self.browse_res)
        nr.addWidget(bt_res)
        el.addLayout(er)
        vr = QHBoxLayout()
        self.cb_variant = QComboBox()
        self.cb_variant.setToolTip("The name in brackets is the one written under each "
                                   "picture in the gallery (sweep.html).")
        vr.addWidget(self.cb_variant, 1)
        self.bt_export1 = QPushButton("Export this one")
        self.bt_export1.setEnabled(False)
        self.bt_export1.clicked.connect(self.export_one)
        vr.addWidget(self.bt_export1)
        self.bt_files = QPushButton("Open its files")
        self.bt_files.setEnabled(False)
        self.bt_files.clicked.connect(self.open_files)
        vr.addWidget(self.bt_files)
        # v2.19: export, build a ROM with SGDK and open it in BlastEm
        self.bt_rom = QPushButton("Test ROM in BlastEm")
        self.bt_rom.setEnabled(False)
        self.bt_rom.setToolTip(
            "Exports this variant, builds a ROM that shows it (SGDK, the C code of\n"
            "report.md) and opens it in BlastEm. The pad pans a picture bigger\n"
            "than the screen. The ROM stays in export/<variant>/rom/<name>.bin.\n"
            "Needs SGDK and Java; asks for the SGDK and BlastEm folders the first\n"
            "time if they are not in C:\\SGDK and C:\\BlastEm.")
        self.bt_rom.clicked.connect(self.test_rom)
        vr.addWidget(self.bt_rom)
        el.addLayout(vr)
        self.cb_variant.currentIndexChanged.connect(self._sync_list)
        self.export_dir = ""
        self._variants = []
        self._sweep_dir = ""

        self.tabs = QTabWidget()
        rw = QWidget()
        rl = QVBoxLayout(rw)
        rl.setContentsMargins(6, 6, 6, 6)
        self.lb_empty = QLabel("Results show here after Generate. Click one to pick it "
                               "for the export below; double-click to see it full size.")
        self.lb_empty.setObjectName("hint")
        rl.addWidget(self.lb_empty)
        self.lst = QListWidget()
        self.lst.setViewMode(QListWidget.IconMode)
        self.lst.setIconSize(QSize(208, 146))
        self.lst.setGridSize(QSize(228, 216))
        self.lst.setResizeMode(QListWidget.Adjust)
        self.lst.setMovement(QListWidget.Static)
        self.lst.setWordWrap(True)
        self.lst.setUniformItemSizes(True)
        self.lst.setMinimumHeight(150)
        self.lst.currentItemChanged.connect(self._pick_result)
        self.lst.itemDoubleClicked.connect(self._open_result)
        rl.addWidget(self.lst, 1)
        rl.addWidget(exp)
        self.tabs.addTab(rw, "Results")

        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setAcceptDrops(False)
        self.log.viewport().setAcceptDrops(False)
        self.log.setStyleSheet("font-family:Consolas,monospace")
        self.tabs.addTab(self.log, "Log")
        root.addWidget(self.tabs, 4)

        self._build_basic()
        self.apply_basic_defaults()
        self._update_card()
        self._update_reg()
        if source:
            self.ed_source.setText(source)
        self.set_mode(0)
        self.update_projection()

    def _group(self, title, values, layout, row, col, ncols=1, off=(), tips=None):
        box = QGroupBox(title)
        inner = QGridLayout(box)
        cbs = {}
        nrows = -(-len(values) // ncols)
        for i, v in enumerate(values):
            cb = QCheckBox(v)
            cb.setChecked(v not in off)
            if tips and v in tips:
                cb.setToolTip(tips[v])
            cb.stateChanged.connect(self.update_projection)
            inner.addWidget(cb, i % nrows, i // nrows)
            cbs[v] = cb
        inner.setRowStretch(nrows, 1)
        layout.addWidget(box, row, col)
        return cbs

    # ---------------- v2.22: Basic mode
    def _chip(self, text, tip=""):
        b = QPushButton(text)
        b.setObjectName("chip")
        b.setCheckable(True)
        b.setCursor(Qt.PointingHandCursor)
        if tip:
            b.setToolTip(tip)
        return b

    def _field(self, lay, text, hint=""):
        row = QHBoxLayout()
        lb = QLabel(text)
        lb.setObjectName("field")
        row.addWidget(lb)
        if hint:
            h = QLabel(hint)
            h.setObjectName("hint")
            row.addSpacing(8)
            row.addWidget(h)
        row.addStretch(1)
        lay.addLayout(row)

    def _build_basic(self):
        lay = QVBoxLayout(self.page_basic)
        lay.setContentsMargins(6, 4, 6, 4)
        lay.setSpacing(8)
        self._field(lay, "Palettes", "how many palettes of 15 colours the picture may "
                                     "use · one row of results each")
        row = QHBoxLayout()
        self.chip_pal = {}
        for n in PALETTES:
            b = self._chip(str(n), f"Make the picture with {n} palette{'s' if n > 1 else ''}"
                                   " (the Mega Drive has 4; sprites share them).")
            b.toggled.connect(lambda on, k=str(n): self._basic_pal(k, on))
            row.addWidget(b)
            self.chip_pal[str(n)] = b
        row.addStretch(1)
        lay.addLayout(row)
        lay.addSpacing(6)
        self._field(lay, "Look", "one column of results each")
        row = QHBoxLayout()
        self.chip_look = {}
        for d, name, tip in BASIC_LOOKS:
            b = self._chip(name, tip)
            b.toggled.connect(lambda on, k=d: self._basic_look(k, on))
            row.addWidget(b)
            self.chip_look[d] = b
        row.addStretch(1)
        lay.addLayout(row)
        lay.addSpacing(6)
        self._field(lay, "Amount of dots", "for every look but Flat")
        row = QHBoxLayout()
        self.sl_amount = QSlider(Qt.Horizontal)
        self.sl_amount.setRange(0, 100)
        self.sl_amount.setSingleStep(5)
        self.sl_amount.setPageStep(25)
        self.sl_amount.setMinimumWidth(260)
        self.sl_amount.setMaximumWidth(360)
        self.sl_amount.setToolTip("0 = no dots · 25 = light · 50 = normal · 75 = strong · "
                                  "100 = most.\nAdvanced takes a list, one column each.")
        self.sl_amount.valueChanged.connect(self._basic_amount)
        row.addWidget(self.sl_amount)
        self.lb_amount = QLabel("")
        self.lb_amount.setMinimumWidth(150)
        row.addWidget(self.lb_amount)
        row.addStretch(1)
        lay.addLayout(row)
        lay.addSpacing(6)
        self._field(lay, "Tile limit", "how many different 8x8 tiles may be on screen")
        row = QHBoxLayout()
        self.cb_limit = QComboBox()
        self.cb_limit.addItem("Fit the screen (recommended)", "screen")
        self.cb_limit.addItem("Fit the screen, plus a lighter version (75%)", "two")
        self.cb_limit.addItem("Custom", "custom")
        self.cb_limit.setToolTip(
            "Fit the screen: the most tiles the busiest screen of the picture needs,\n"
            "so nothing is cut. The lighter version cuts to 75% of that, leaving\n"
            "video memory for sprites and text (one more row of results).\n"
            "Custom: your own number of tiles.")
        self.cb_limit.currentIndexChanged.connect(self._basic_limit)
        row.addWidget(self.cb_limit)
        self.sp_limit = QSpinBox()
        self.sp_limit.setRange(8, 4096)
        self.sp_limit.setSingleStep(10)
        self.sp_limit.setValue(1000)
        self.sp_limit.setSuffix(" tiles")
        self.sp_limit.valueChanged.connect(self._basic_limit)
        row.addWidget(self.sp_limit)
        row.addStretch(1)
        lay.addLayout(row)
        lay.addSpacing(6)
        self._field(lay, "Shadow and highlight")
        row = QHBoxLayout()
        self.chip_shadow = self._chip(
            "Also try shadow and highlight",
            "Also make each result with the shadow and highlight of the Mega Drive:\n"
            "darker and lighter shades of the same palettes, for more tones.\n"
            "One more row of results.")
        self.chip_shadow.toggled.connect(self._basic_shadow)
        row.addWidget(self.chip_shadow)
        row.addStretch(1)
        lay.addLayout(row)
        lay.addSpacing(10)
        self.strip = QFrame()
        self.strip.setObjectName("strip")
        sl = QHBoxLayout(self.strip)
        sl.setContentsMargins(10, 6, 6, 6)
        self.lb_strip = QLabel("")
        self.lb_strip.setWordWrap(True)
        sl.addWidget(self.lb_strip, 1)
        bt = QPushButton("Back to defaults")
        bt.setToolTip("Puts the Advanced settings listed here back to their defaults.")
        bt.clicked.connect(self.reset_hidden)
        sl.addWidget(bt)
        lay.addWidget(self.strip)
        lay.addStretch(1)

    def apply_basic_defaults(self):
        """The starting point of the window: a small sweep the Basic mode shows."""
        for k, cb in self.cb_palettes.items():
            cb.setChecked(k in BASIC_PALETTES)
        for k, cb in self.cb_dithers.items():
            cb.setChecked(k in BASIC_DITHERS)
        for k, cb in self.cb_modes.items():
            cb.setChecked(k == "normal")
        self.ed_strengths.setText(str(BASIC_AMOUNT))
        self.ed_t1.setText("max")
        self.ed_t2.setText("")

    def set_mode(self, i):
        self.stack.setCurrentIndex(i)
        btn = self.bt_basic if i == 0 else self.bt_adv
        if not btn.isChecked():
            btn.setChecked(True)
        self.lb_info.setVisible(i == 1)
        if i == 0:
            self._basic_from_adv()

    def _basic_from_adv(self):
        """The Basic controls show what the Advanced ones hold."""
        self._sync = True
        try:
            for k, b in self.chip_pal.items():
                b.setChecked(self.cb_palettes[k].isChecked())
                b.setEnabled(self.cb_palettes[k].isEnabled())
            for k, b in self.chip_look.items():
                b.setChecked(self.cb_dithers[k].isChecked())
            st = self.strengths()
            amount = BASIC_AMOUNT
            if st:
                try:
                    amount = int(round(float(st[0])))
                except ValueError:
                    pass
            self.sl_amount.setValue(amount)
            t1, t2 = self.ed_t1.text().strip(), self.ed_t2.text().strip()
            if t1.lower() == "max" and not t2:
                self.cb_limit.setCurrentIndex(0)
            elif not t1 and not t2:
                self.cb_limit.setCurrentIndex(1)
            else:
                self.cb_limit.setCurrentIndex(2)
                try:
                    self.sp_limit.setValue(int(t1 or t2))
                except ValueError:
                    pass
            self.chip_shadow.setChecked(self.cb_modes["both"].isChecked())
        finally:
            self._sync = False
        self._amount_label()
        self.sp_limit.setVisible(self.cb_limit.currentData() == "custom")
        self._refresh_strip()

    def _amount_label(self):
        v = self.sl_amount.value()
        word = ("no dots" if v == 0 else "light" if v <= 30 else "normal" if v <= 55
                else "strong" if v <= 80 else "most")
        self.lb_amount.setText(f"{v}%  ({word})")
        dotted = any(b.isChecked() for k, b in self.chip_look.items() if k != "none")
        self.sl_amount.setEnabled(dotted)

    def _basic_pal(self, k, on):
        if not self._sync:
            self.cb_palettes[k].setChecked(on)
            self._refresh_strip()

    def _basic_look(self, k, on):
        if not self._sync:
            self.cb_dithers[k].setChecked(on)
            self._amount_label()
            self._refresh_strip()

    def _basic_amount(self, v):
        self._amount_label()
        if not self._sync:
            self.ed_strengths.setText(str(v))
            self._refresh_strip()

    def _basic_limit(self, *_):
        mode = self.cb_limit.currentData()
        self.sp_limit.setVisible(mode == "custom")
        if self._sync:
            return
        if mode == "screen":
            self.ed_t1.setText("max")
            self.ed_t2.setText("")
        elif mode == "two":
            self.ed_t1.setText("")
            self.ed_t2.setText("")
        else:
            n = str(self.sp_limit.value())
            self.ed_t1.setText(n)
            self.ed_t2.setText(n)
        self._refresh_strip()

    def _basic_shadow(self, on):
        if not self._sync:
            self.cb_modes["normal"].setChecked(True)
            self.cb_modes["both"].setChecked(on)
            self._refresh_strip()

    @staticmethod
    def _set_color(b, hexv):
        b.setProperty("hex", hexv)
        light = sum(int(hexv[i:i + 2], 16) for i in (0, 2, 4)) > 380
        b.setText("#" + hexv)
        b.setStyleSheet(f"background:#{hexv}; color:{'#000' if light else '#fff'};")

    def hidden_changes(self):
        """The settings the Basic mode does not show that are not at their
        default: (name, how to put it back)."""
        out = []

        def add(cond, name, reset):
            if cond:
                out.append((name, reset))
        add(self.rs.value() != "none", "resize", lambda: self.rs.ck_on.setChecked(False))
        add(bool(self.ed_palfile.text().strip()), "palette file",
            lambda: self.ed_palfile.setText(""))
        add(not self.ck_gain.isChecked(), "brightness gain",
            lambda: self.ck_gain.setChecked(True))
        add(self.sp_bright.value() != 0, "brightness offset",
            lambda: self.sp_bright.setValue(0))
        add(self.ck_fine.isChecked(), "fine palette search",
            lambda: self.ck_fine.setChecked(False))
        add(not self.ck_lab.isChecked(), "Lab off", lambda: self.ck_lab.setChecked(True))
        add(bool(self.ed_rgbw.text().strip()),
            "RGB weights " + self.ed_rgbw.text().strip(), lambda: self.ed_rgbw.setText(""))
        add(self.sp_cweight.value() != 100, f"colour weight {self.sp_cweight.value()}%",
            lambda: self.sp_cweight.setValue(100))
        add(self.sp_solid.value() != 50, f"solid vs dots {self.sp_solid.value()}%",
            lambda: self.sp_solid.setValue(50))
        add(self.ck_grey.isChecked(), "grey mode", lambda: self.ck_grey.setChecked(False))
        add(self.ed_uniform.text().strip() not in ("", "0"), "normal/shadow uniformity",
            lambda: self.ed_uniform.setText("0"))
        add(self.ed_second.text().strip() not in ("", "0"), "second plane",
            lambda: self.ed_second.setText("0"))
        add(self.cb_view.currentIndex() != 0, "view height 240",
            lambda: self.cb_view.setCurrentIndex(0))
        add(self.ck_margin.isChecked(), "scroll margin",
            lambda: self.ck_margin.setChecked(False))
        add(self.cb_scope.currentIndex() != 0, "cap applies to",
            lambda: self.cb_scope.setCurrentIndex(0))
        add(self.cb_backdrop.currentIndex() != 0, "backdrop colour",
            lambda: self.cb_backdrop.setCurrentIndex(0))
        add(self.cb_over.currentIndex() != 0, "over 512 px",
            lambda: self.cb_over.setCurrentIndex(0))
        add(not self.ck_pad.isChecked() or self.bt_pad.property("hex") != "FFFFFF",
            "padding", lambda: (self.ck_pad.setChecked(True),
                                self._set_color(self.bt_pad, "FFFFFF")))
        add(self.bt_bg.property("hex") != "FFFFFF", "colour behind transparent pixels",
            lambda: self._set_color(self.bt_bg, "FFFFFF"))
        add(self.cb_paldith.currentIndex() != 0, "palette optimized with",
            lambda: self.cb_paldith.setCurrentIndex(0))
        add(self.sp_var.value() != 1, f"{self.sp_var.value()} variations",
            lambda: self.sp_var.setValue(1))
        add(self.sp_seed.value() != 0, f"seed {self.sp_seed.value()}",
            lambda: self.sp_seed.setValue(0))
        add(self.ck_export.isChecked(), "export every result",
            lambda: self.ck_export.setChecked(False))
        add(not self.ck_clean.isChecked() or not self.ck_contour.isChecked(),
            "shadow borders and contours",
            lambda: (self.ck_clean.setChecked(True), self.ck_contour.setChecked(True)))
        looks = {d for d, _, _ in BASIC_LOOKS}
        more = [d for d, cb in self.cb_dithers.items() if cb.isChecked() and d not in looks]
        add(bool(more), f"{len(more)} more dither{'s' if len(more) > 1 else ''} "
                        f"({', '.join(more)})",
            lambda: [self.cb_dithers[d].setChecked(False) for d in more])
        add(len(self.strengths()) != 1, "several amounts of dots",
            lambda: self.ed_strengths.setText(str(self.sl_amount.value())))
        add(self.cb_modes["shadow"].isChecked() or self.cb_modes["highlight"].isChecked()
            or not self.cb_modes["normal"].isChecked(), "modes",
            lambda: (self.cb_modes["normal"].setChecked(True),
                     self.cb_modes["shadow"].setChecked(False),
                     self.cb_modes["highlight"].setChecked(False)))
        t1, t2 = self.ed_t1.text().strip(), self.ed_t2.text().strip()
        add(not ((t1.lower() == "max" and not t2) or (not t1 and not t2)
                 or (t1 and t1 == t2)), "tile limits",
            lambda: (self.ed_t1.setText("max"), self.ed_t2.setText("")))
        return out

    def _refresh_strip(self):
        if not hasattr(self, "strip"):
            return
        ch = self.hidden_changes()
        self.strip.setVisible(bool(ch))
        if ch:
            self.lb_strip.setText(
                f"{len(ch)} Advanced setting{'s' if len(ch) > 1 else ''} in use: "
                + ", ".join(n for n, _ in ch) + ".")

    def reset_hidden(self):
        for _, reset in self.hidden_changes():
            reset()
        self._basic_from_adv()
        self.update_projection()

    # ---------------- v2.22: the picture card
    def _update_card(self):
        if not hasattr(self, "bt_drop"):
            return
        p = self.ed_source.text().strip() if hasattr(self, "ed_source") else ""
        pm = QPixmap(p) if p and self.width and self.height else QPixmap()
        if not pm.isNull():
            self.bt_drop.setIcon(QIcon(pm.scaled(226, 160, Qt.KeepAspectRatio,
                                                 Qt.SmoothTransformation)))
            self.bt_drop.setText("")
            ow, oh = self.rs.src_w or self.width, self.rs.src_h or self.height
            lines = [os.path.basename(p), f"{ow} × {oh} px"
                     + (f"  →  {self.width} × {self.height}"
                        if (ow, oh) != (self.width, self.height) else "")]
            si = getattr(self, "src_info", None)
            if si:
                lines.append(f"{si['cores']:,} colours · {si['cores_md']} after rounding "
                             "to the Mega Drive's 512".replace(",", " "))
            pan = self.width > 320 or self.height > 224
            lines.append("Bigger than one screen: it scrolls" if pan else "Fits one screen")
            if si:
                lines.append(f"Busiest screen: {si['pior_tela']} different tiles")
            self.lb_src.setText("\n".join(lines))
        else:
            self.bt_drop.setIcon(QIcon())
            self.bt_drop.setText("Drop an image here\nor click to browse")
            self.lb_src.setText("")

    def _update_reg(self, *_):
        if not hasattr(self, "lb_reg") or not hasattr(self, "ed_regions"):
            return
        r = self.ed_regions.text().strip()
        self.bt_regoff.setVisible(bool(r))
        self.lb_reg.setText(f"Regions: {os.path.basename(r)} (used in this sweep)" if r
                            else "No regions: the whole picture follows the settings.")

    # ---------------- v2.22: the results grid
    def _fill_results(self, folder, variants):
        self._sweep_dir = folder
        self._variants = list(variants)
        self.lst.blockSignals(True)
        self.lst.clear()
        for i, v in enumerate(self._variants):
            th = os.path.join(folder, v.get("thumb") or "")
            pm = QPixmap(th) if v.get("thumb") and os.path.isfile(th) else QPixmap()
            perc = v.get("de_perceived", v.get("de_mean", 0.0))
            e = md.engine_of(v)
            eng = (" · " + md.engine_label(e)) if "learn" in v and e != (True, "lab") else ""
            text = (f'{v["palettes"]} palette{"s" if v["palettes"] > 1 else ""} · '
                    f'{v["column"]}\n{v["mode"]}{eng}\n'
                    f'perc {perc:.2f} · {v["tiles"]} tiles'
                    + ("" if v.get("cap_ok", True) else " · CAP!"))
            icon = QIcon(pm) if not pm.isNull() else QIcon()
            if not pm.isNull():
                icon.addPixmap(pm, QIcon.Selected)   # the picked result keeps its colours
            it = QListWidgetItem(icon, text)
            it.setData(Qt.UserRole, i)
            it.setToolTip(md.variant_label(v) + "\n" + md.variant_stem(v))
            self.lst.addItem(it)
        self.lst.blockSignals(False)
        self.lb_empty.setVisible(not self._variants)
        if self._variants:
            self._sync_list(self.cb_variant.currentIndex())

    def _pick_result(self, cur, prev=None):
        if cur is not None:
            i = cur.data(Qt.UserRole)
            if i is not None and i < self.cb_variant.count():
                self.cb_variant.setCurrentIndex(i)

    def _sync_list(self, i):
        if not hasattr(self, "lst") or i is None or i < 0 or i >= self.lst.count():
            return
        self.lst.blockSignals(True)
        self.lst.setCurrentRow(i)
        self.lst.blockSignals(False)

    def _open_result(self, item):
        i = item.data(Qt.UserRole)
        if i is None or i >= len(self._variants):
            return
        v = self._variants[i]
        for key in ("full", "thumb"):
            if v.get(key):
                f = os.path.join(self._sweep_dir, v[key])
                if os.path.isfile(f):
                    QDesktopServices.openUrl(QUrl.fromLocalFile(f))
                    return

    def browse_source(self):
        p, _ = QFileDialog.getOpenFileName(
            self, "Source image", "",
            "Images (*.png *.jpg *.jpeg *.bmp *.gif *.webp);;All files (*)")
        if p:
            self.ed_source.setText(p)

    def _color_button(self, hexv):
        b = QPushButton()
        b.setProperty("hex", hexv)

        def paint():
            hx = b.property("hex")
            light = sum(int(hx[i:i + 2], 16) for i in (0, 2, 4)) > 380
            b.setText("#" + hx)
            b.setStyleSheet(f"background:#{hx}; color:{'#000' if light else '#fff'};")

        def pick():
            c = QColorDialog.getColor(QColor("#" + b.property("hex")), self)
            if c.isValid():
                b.setProperty("hex", c.name()[1:].upper())
                paint()

        b.clicked.connect(pick)
        paint()
        return b

    def browse_res(self):
        p = QFileDialog.getExistingDirectory(self, "res folder", self.ed_res.text().strip())
        if p:
            self.ed_res.setText(p)

    def browse_palfile(self):
        ps, _ = QFileDialog.getOpenFileNames(
            self, "Palette file(s)", "",
            "Palettes (*.pal *.png);;All files (*)")
        if ps:
            self.ed_palfile.setText(";".join(ps))

    def palfile_changed(self):
        """Read the palette file(s) now, so a wrong file shows before the run."""
        text = self.ed_palfile.text().strip()
        self.fixed_n = 0
        ok_style, bad_style = "color:#2a7", "color:#d44;font-weight:bold"
        if not text:
            self.lb_pal.setText("")
        else:
            try:
                pals, notes = md.load_palette_set(text, (0, 0, 0))
                self.fixed_n = len(pals)
                self.lb_pal.setStyleSheet(ok_style)
                self.lb_pal.setText(
                    f"{self.fixed_n} palette{'s' if self.fixed_n > 1 else ''} from the "
                    f"file - no palette is made, the Palettes boxes are ignored. "
                    + " · ".join(notes))
            except BaseException as exc:   # SystemExit too: never close the window
                self.lb_pal.setStyleSheet(bad_style)
                self.lb_pal.setText(f"palette file: {exc}")
                self.fixed_n = -1
        fixed = self.fixed_n > 0
        for cb in self.cb_palettes.values():
            cb.setEnabled(not fixed)
        self.cb_paldith.setEnabled(not fixed)
        self.update_projection()

    def browse_out(self):
        p = QFileDialog.getExistingDirectory(self, "Output folder")
        if p:
            self.ed_out.setText(p)

    # ---------------- drag and drop
    @staticmethod
    def _first_local_file(mime):
        if not mime.hasUrls():
            return ""
        for url in mime.urls():
            p = url.toLocalFile()
            if p and os.path.isfile(p):
                return p
        return ""

    def _drag_hint(self, on):
        self.ed_source.setStyleSheet("border:2px solid #2a7" if on else "")
        self.bt_drop.setStyleSheet("border:2px dashed #2a7" if on else "")

    def dragEnterEvent(self, e):
        if self._first_local_file(e.mimeData()):
            self._drag_hint(True)
            e.acceptProposedAction()
        else:
            e.ignore()

    def dragMoveEvent(self, e):
        if self._first_local_file(e.mimeData()):
            e.acceptProposedAction()
        else:
            e.ignore()

    def dragLeaveEvent(self, e):
        self._drag_hint(False)
        super().dragLeaveEvent(e)

    def dropEvent(self, e):
        self._drag_hint(False)
        p = self._first_local_file(e.mimeData())
        if not p:
            e.ignore()
            return
        self.ed_source.setText(p)
        if not self.width or not self.height:
            self._log("not an image file: " + p)
        e.acceptProposedAction()

    def open_regions(self):
        """v2.18: the Regions window, on this sweep's source image."""
        p = self.ed_source.text().strip()
        if not p or not os.path.isfile(p):
            QMessageBox.warning(self, "Regions", "Select the source image first.")
            return
        import regions_gui
        w = self.regions_win
        if w is None or not w.isVisible():
            w = regions_gui.RegionsWindow(p)
            w.saved.connect(self.ed_regions.setText)
            self.regions_win = w
        elif os.path.abspath(w.source) != os.path.abspath(p):
            w.open_image(p)
        w.show()
        w.raise_()
        w.activateWindow()

    def _regions_file(self):
        p = self.ed_source.text().strip()
        return md.regions_path_for(p) if p else ""

    def source_changed(self):
        p = self.ed_source.text().strip()
        old = getattr(self, "source", "")
        self.source = p
        # v2.18: the regions of this image, when it has them
        if hasattr(self, "ed_regions"):
            rf = self._regions_file()
            cur = self.ed_regions.text().strip()
            if not cur or (old and cur == md.regions_path_for(old)) or cur == rf:
                self.ed_regions.setText(rf if rf and os.path.isfile(rf) else "")
            # "Clear" must stick: only a file that appears later is filled in
            self._regions_seen = rf if rf and os.path.isfile(rf) else None
        self.width = self.height = 0
        if p and os.path.isfile(p):
            try:
                with Image.open(p) as im:
                    self.width, self.height = im.size
            except Exception:
                pass
        self.rs.set_source_size(self.width, self.height)
        if self.width and self.height:
            # the sweep works on the resized picture: size and tiles follow it
            try:
                self.width, self.height = md.resize_size(self.width, self.height,
                                                         self.rs.value())
            except BaseException as exc:
                self._log(f"resize: {exc}")
        self.src_info = None
        if self.width and self.height:
            QApplication.setOverrideCursor(Qt.WaitCursor)
            try:
                md.set_view_height(240 if self.cb_view.currentIndex() == 1 else 224)
                md.set_scroll_margin(self.ck_margin.isChecked())
                rgb, _ = md.pad8(md.resize_to(md.load(p), self.rs.value(), self.rs.method()))
                self.src_info = md.preflight(rgb)
                ag = md.auto_gain(rgb)
                self.lb_autogain.setText(
                    f"(auto for this image: x{ag:.2f}"
                    + (", no change)" if ag <= 1.0001 else ")"))
            except BaseException as exc:   # SystemExit too: never close the window
                self._log(f"source analysis failed: {exc}")
            finally:
                QApplication.restoreOverrideCursor()
        self._update_card()
        self.update_projection()

    def selected(self, cbs):
        return [v for v, cb in cbs.items() if cb.isChecked()]

    def paldith(self):
        cb = getattr(self, "cb_paldith", None)
        return (cb.currentData() if cb is not None else None) or "same"

    def budget_values(self):
        """The budgets the core will use (same rule as the sweep)."""
        si = getattr(self, "src_info", None)
        if not si:
            return None
        text = ",".join(t for t in (self.ed_t1.text().strip(),
                                    self.ed_t2.text().strip()) if t)
        try:
            return md._parse_budgets(text, si["pior_tela"])[0]
        except SystemExit:
            return None

    def budget_count(self):
        """How many distinct budgets the core will use (usually 2)."""
        bv = self.budget_values()
        if bv:
            return len(bv)
        t1, t2 = self.ed_t1.text().strip(), self.ed_t2.text().strip()
        if t1.lower() == "max" and not t2:
            return 1
        vals = []
        for text in (self.ed_t1.text().strip(), self.ed_t2.text().strip()):
            if text:
                try:
                    v = int(text)
                    if v > 0:
                        vals.append(max(8, v))
                except ValueError:
                    return 2
        if len(vals) <= 1:
            return 2
        return len(set(vals))

    def projection(self):
        pals = self.selected(self.cb_palettes)
        if getattr(self, "fixed_n", 0) > 0:
            pals = [str(self.fixed_n)]   # the file decides the palette count
        modes = self.selected(self.cb_modes)
        diths = self.selected(self.cb_dithers)
        strengths = self.strengths()
        specs = 0
        for d in diths:
            specs += 1 if d == "none" else len(strengths)
        budgets = self.budget_count()
        specs *= len(self.uniforms()) * len(self.seconds())
        samples = len(pals) * len(modes) * specs * budgets * self.sp_var.value()
        samples *= max(1, self.engines())   # one result per colour measure
        all_checked = (len(pals) == len(PALETTES) and len(modes) == len(MODES)
                       and len(diths) == len(DITHERS)
                       and len(strengths) >= 3)
        return pals, modes, diths, strengths, specs, budgets, samples, all_checked

    def uniforms(self):
        """The uniformity list typed (0..1 each); [0.0] when it does not read."""
        ed = getattr(self, "ed_uniform", None)
        if ed is None:
            return [0.0]
        try:
            return md.parse_uniforms(ed.text())
        except SystemExit:
            return [0.0]

    def seconds(self):
        """The second plane list typed (0..1 each); [0.0] when it does not read."""
        ed = getattr(self, "ed_second", None)
        if ed is None:
            return [0.0]
        try:
            return md.parse_uniforms(ed.text(), "second plane")
        except SystemExit:
            return [0.0]

    def n_second(self, pals, modes, diths):
        """How many two-plane palette searches the sweep will run."""
        if getattr(self, "fixed_n", 0) > 0:
            return 0
        per = len(diths) if self.paldith() == "same" else 1
        both = len(modes) > 1 and any(m in ("shadow", "both") for m in modes)
        return (sum(int(p) > 1 for p in pals) * per * self.sp_var.value()
                * len(self.uniforms()) * sum(q > 0 for q in self.seconds()) * (1 + both)
                * self.engines())

    def strengths(self):
        """The dither strengths typed, as the core spells them; [] when wrong."""
        try:
            return md.parse_strengths(self.ed_strengths.text())
        except SystemExit:
            return []

    def rgb_weight_sets(self):
        """The sets of RGB weights typed; None when one is wrong."""
        ed = getattr(self, "ed_rgbw", None)
        if ed is None:
            return []
        try:
            return md.parse_weight_sets(ed.text().strip() or ";")
        except SystemExit:
            return None

    def engine_list(self):
        """The columns of each result: Lab and each set of RGB weights."""
        return md.engines_for(";".join(self.rgb_weight_sets() or []) or ";",
                              lab=(self.ck_lab.isChecked() if hasattr(self, "ck_lab")
                                   else True))

    def rgb_weights_on(self):
        return bool(self.rgb_weight_sets())

    def engines(self):
        """How many times each result is made (one per colour measure)."""
        return len(self.engine_list())

    def learn_seconds(self, pals, modes, diths):
        """Estimated time of the palette search of v2.21 (one per measure)."""
        if getattr(self, "fixed_n", 0) > 0 or not self.width or not self.height:
            return 0.0
        return md.learn_search_seconds(
            self.width, self.height, pals,
            diths if self.paldith() == "same" else [self.paldith()], modes,
            self.uniforms(), self.sp_var.value()) * self.engines()

    def fine_seconds(self, pals, modes, diths):
        """Estimated time of the fine palette searches (0 when off)."""
        if not self.ck_fine.isChecked() or getattr(self, "fixed_n", 0) > 0:
            return 0.0
        return md.fine_search_seconds(
            pals, diths if self.paldith() == "same" else [self.paldith()], modes,
            self.uniforms(), self.seconds(), self.sp_var.value()) * self.engines()

    def n_opt(self, pals, diths):
        """How many palette optimizations the sweep will run (0 with a file)."""
        if getattr(self, "fixed_n", 0) > 0:
            return 0
        per = len(diths) if self.paldith() == "same" else 1
        return (len(pals) * per * self.sp_var.value()   # one search per seed too
                * self.engines())

    def update_projection(self):
        pals, modes, diths, strengths, specs, budgets, samples, all_checked = \
            self.projection()
        self._refresh_strip()
        if not self.width or not self.height:
            self.lb_info.setText("Select an image to see the projected samples.")
            self.lb_short.setText("Drop an image to start.")
            self.lb_warn.setText("")
            return
        pan = self.width > 320 or self.height > 224
        est = md.estimate_sweep_seconds(self.width, self.height, samples, getattr(self, 'src_info', None), self.budget_values(), self.n_opt(pals, diths),
                                        self.n_second(pals, modes, diths),
                                        self.fine_seconds(pals, modes, diths)
                                        + self.learn_seconds(pals, modes, diths))
        full_mb = (0.35 * self.width * self.height * samples / 1_000_000.0
                   if self.ck_full.isChecked() else 0.0)
        src = ""
        si = getattr(self, "src_info", None)
        if si:
            src = (f"SOURCE: {si['cores']} colors ({si['cores_md']} on the MD grid) · "
                   f"{si['tiles_unicos']} unique tiles in the image · "
                   f"worst {md.view_label()} view {si['pior_tela']} unique tiles\n")
        self.lb_info.setText(
            src + f"{self.width}x{self.height} · {'pan background' if pan else 'static image'} · "
            f"{len(pals)} palettes × {len(modes)} modes × {specs} dither/strength "
            f"columns × {budgets} budgets"
            + (f" × {self.sp_var.value()} variations (seeds {self.sp_seed.value()} to "
               f"{self.sp_seed.value() + self.sp_var.value() - 1})"
               if self.sp_var.value() > 1 else
               (f" · seed {self.sp_seed.value()}" if self.sp_seed.value() else ""))
            + f" = {samples} samples · "
            f"rough estimate {est / 60.0:.1f} min · "
            f"full PNGs ~{full_mb:.1f} MB")
        mins = est / 60.0
        self.lb_short.setText(
            f"{samples} result{'s' if samples != 1 else ''} · "
            + ("under a minute" if mins < 1 else f"about {mins:.0f} min"))
        msgs = []
        if all_checked:
            msgs.append(f"WARNING: every option is checked: {samples} samples "
                        f"(~{est / 60.0:.1f} min rough estimate, "
                        f"~{full_mb:.1f} MB of full PNGs).")
        if self.width > 512 or self.height > 512:
            over = self.cb_over.currentData() if hasattr(self, "cb_over") else "none"
            if over == "split":
                n_seg = len(md.segments_of(self.height, self.width))
                msgs.append(f"Image above 512x512: split into {n_seg} segments, "
                            f"one sweep each ({n_seg} x the samples above).")
            elif over == "resize":
                msgs.append("Image above 512x512: shrunk to fit the 512 px plane.")
            else:
                msgs.append("WARNING: image is above 512x512 and kept at its size "
                            "(Over 512 px: keep); the ROM must handle the plane limit.")
        if any(self.seconds()) and "1" in [str(p) for p in pals]:
            msgs.append("The second plane needs 2 palettes or more: the rows with "
                        "1 palette do not change.")
        if self.ck_fine.isChecked() and getattr(self, "fixed_n", 0) > 0:
            msgs.append("Fine palette search has nothing to do: the palettes come "
                        "from the file.")
        if self.rgb_weights_on() and self.ck_grey.isChecked():
            msgs.append("In grey mode the RGB weight columns measure grey too, like "
                        "the Lab one.")
        if self.rgb_weight_sets() is None:
            msgs.append("RGB weights: give each set as three numbers above 0, "
                        "red-green-blue (2-4-1; 3-6-1).")
        elif not self.engine_list():
            msgs.append("Colour measure: tick Lab or give RGB weights.")
        self.lb_warn.setText(" ".join(msgs))
        if not strengths:
            self.lb_warn.setText("Dither strength: give percentages from 0 to 100, "
                                 "separated by commas (25, 50, 75).")
        if not pals or not modes or not diths:
            self.lb_warn.setText("Select at least one option in every group.")

    def generate(self):
        p = self.ed_source.text().strip()
        if not p or not os.path.isfile(p):
            QMessageBox.warning(self, "Source", "Select a valid image first.")
            return
        pals, modes, diths, strengths, specs, budgets, samples, all_checked = \
            self.projection()
        if not strengths:
            try:
                md.parse_strengths(self.ed_strengths.text())
            except SystemExit as e:
                QMessageBox.warning(self, "Dither strength", str(e))
            return
        if not pals or not modes or not diths:
            QMessageBox.warning(self, "Axes", "Select at least one option in every group.")
            return
        if self.fixed_n < 0:
            QMessageBox.warning(self, "Palette file",
                                "The palette file could not be read:\n\n"
                                + self.lb_pal.text() + "\n\nFix it or clear the field.")
            return
        for text in (self.ed_t1.text().strip(), self.ed_t2.text().strip()):
            if text and text.lower() != "max":
                try:
                    int(text)
                except ValueError:
                    QMessageBox.warning(self, "Max tiles",
                                        "The two max-tile fields must be integers, max "
                                        "or blank.")
                    return
        if all_checked:
            est = md.estimate_sweep_seconds(self.width, self.height, samples, getattr(self, 'src_info', None), self.budget_values(), self.n_opt(pals, diths),
                                        self.n_second(pals, modes, diths),
                                        self.fine_seconds(pals, modes, diths)
                                        + self.learn_seconds(pals, modes, diths))
            full_mb = (0.35 * self.width * self.height * samples / 1_000_000.0
                       if self.ck_full.isChecked() else 0.0)
            r = QMessageBox.warning(
                self, "Large sweep",
                f"Every option is checked.\n\n{samples} samples will be generated "
                f"(~{est / 60.0:.1f} min rough estimate).\n"
                f"Full-size PNGs: ~{full_mb:.1f} MB.\n\nContinue?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if r != QMessageBox.Yes:
                return

        try:
            md.parse_uniforms(self.ed_uniform.text())
        except SystemExit as e:
            QMessageBox.warning(self, "Normal/shadow uniformity", str(e))
            return
        try:
            md.parse_uniforms(self.ed_second.text(), "second plane")
        except SystemExit as e:
            QMessageBox.warning(self, "Second plane", str(e))
            return
        if self.rgb_weight_sets() is None:
            try:
                md.parse_weight_sets(self.ed_rgbw.text())
            except SystemExit as e:
                QMessageBox.warning(self, "RGB weights", str(e))
            return
        if not self.engine_list():
            QMessageBox.warning(self, "Colour measure",
                                "Tick Lab or give at least one set of RGB weights.")
            return
        regions = self.ed_regions.text().strip() or None
        if regions:
            if self.regions_win is not None and self.regions_win.isVisible() \
                    and self.regions_win.dirty:
                r = QMessageBox.question(
                    self, "Regions", "The Regions window has changes that are not "
                    "saved. Save them before the sweep?",
                    QMessageBox.Save | QMessageBox.Ignore | QMessageBox.Cancel,
                    QMessageBox.Save)
                if r == QMessageBox.Cancel:
                    return
                if r == QMessageBox.Save and not self.regions_win.save():
                    return
            try:
                reg = md.load_regions(regions)
                with Image.open(p) as im:
                    sw_, sh_ = im.size
                if reg["mask"].shape != (sh_, sw_):
                    raise SystemExit(
                        f"the regions were marked on a {reg['mask'].shape[1]}x"
                        f"{reg['mask'].shape[0]} picture, but the source is "
                        f"{sw_}x{sh_}: open \"Mark regions…\" and mark it again")
            except SystemExit as e:
                QMessageBox.warning(self, "Regions", str(e))
                return
        args = argparse.Namespace(
            cmd="sweep", source=p, out=self.ed_out.text().strip() or None,
            palettes=",".join(pals), dithering=",".join(diths),
            dither_strength=",".join(strengths), modes=",".join(modes),
            palette_dither=self.paldith(), palette_rounds=2,
            export=self.ck_export.isChecked(), workers=self.sp_workers.value(),
            shadow_dotted_edges=not self.ck_clean.isChecked(),
            shadow_free_contours=not self.ck_contour.isChecked(),
            max_tiles=f"{self.ed_t1.text().strip()},{self.ed_t2.text().strip()}",
            cap_scope=self.cb_scope.currentData(), crop=None, full=self.ck_full.isChecked(),
            gain="auto" if self.ck_gain.isChecked() else f"{self.sp_gain.value():.2f}",
            brightness=float(self.sp_bright.value()),
            palette_file=self.ed_palfile.text().strip() or None,
            color_weight=self.sp_cweight.value() / 100.0,
            solid=self.sp_solid.value() / 100.0,
            uniform=self.ed_uniform.text().strip() or "0",
            second=self.ed_second.text().strip() or "0",
            fine=self.ck_fine.isChecked(),
            rgb_weights=";".join(self.rgb_weight_sets() or []),
            no_lab=not self.ck_lab.isChecked(),
            regions=regions,
            grey=self.ck_grey.isChecked(),
            bg_color=self.bt_bg.property("hex"), no_pad=not self.ck_pad.isChecked(),
            pad_color=self.bt_pad.property("hex"),
            backdrop="color" if self.cb_backdrop.currentIndex() == 1 else "border",
            backdrop_color=(self.bt_backdrop.property("hex")
                            if self.cb_backdrop.currentIndex() == 1 else None),
            oversize=self.cb_over.currentData(),
            seed=self.sp_seed.value(), variations=self.sp_var.value(),
            view_height=240 if self.cb_view.currentIndex() == 1 else 224,
            scroll_margin=self.ck_margin.isChecked(),
            resize=self.rs.value(), resize_method=self.rs.method(),
        )
        self.log.clear()
        self.tabs.setCurrentIndex(1)
        self.bt_run.setEnabled(False)
        self.bt_open.setEnabled(False)
        self.actual_out = ""
        self.worker = _Worker(args)
        self.worker.log.connect(self._log)
        self.worker.done.connect(self._done)
        self.worker.start()

    def changeEvent(self, e):
        super().changeEvent(e)
        if e.type() == e.Type.ActivationChange and self.isActiveWindow() \
                and hasattr(self, "ed_regions") and not self.ed_regions.text().strip():
            rf = self._regions_file()
            if rf and os.path.isfile(rf) and getattr(self, "_regions_seen", None) != rf:
                self._regions_seen = rf
                self.ed_regions.setText(rf)

    def closeEvent(self, e):
        """Closing during a sweep: ask, then stop the worker processes cleanly.

        Qt aborts the whole program when a window closes while its worker
        thread still runs, so the close is handled here instead."""
        if self.worker is not None and self.worker.isRunning():
            r = QMessageBox.question(
                self, "Sweep running",
                "A sweep is still running. Stop it and close?" + chr(10) + chr(10) +
                "The variants already finished stay in the output folder, "
                "but the HTML page is only written at the end.",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if r != QMessageBox.Yes:
                e.ignore()
                return
            try:
                md.stop_sweep()
            finally:
                os._exit(0)
        e.accept()

    def _log(self, text):
        cur = self.log.textCursor()
        cur.movePosition(QTextCursor.End)
        self.log.setTextCursor(cur)
        self.log.insertPlainText(text)

    def _done(self, ok, out):
        self.bt_run.setEnabled(True)
        self.actual_out = out if ok else ""
        self.split_dir = ""
        if ok and out:
            self.bt_open.setEnabled(True)
            parent = os.path.dirname(os.path.normpath(out))
            if os.path.isfile(os.path.join(parent, "split.json")):
                # v2.16: a split image - one sweep per segment; the gallery
                # button opens the list, the export box starts on segment 1
                self.split_dir = parent
                self.ed_out.setText(parent)
                self._log(f"\nsplit into segments: {parent}\n"
                          "  the export box shows segment 1; Browse... picks another "
                          "segment folder\n")
            else:
                self.ed_out.setText(out)
            self.ed_sweep.setText(out)
            self.tabs.setCurrentIndex(0)
            self._log(f"\nsweep written to: {out}\n")
        else:
            self._log(f"\nsweep failed: {out}\n")

    # ---------------- export of one variant
    def browse_sweep(self):
        p = QFileDialog.getExistingDirectory(self, "Sweep folder")
        if p:
            self.ed_sweep.setText(p)

    def load_variants(self):
        self.cb_variant.clear()
        if hasattr(self, "lst"):
            self._fill_results("", [])
        self.bt_export1.setEnabled(False)
        if hasattr(self, "bt_rom"):
            self.bt_rom.setEnabled(False)
        folder = self.ed_sweep.text().strip()
        if not folder or not os.path.isfile(os.path.join(folder, "sweep.json")):
            if folder:
                self.cb_variant.addItem("(no sweep.json in this folder)")
            return
        try:
            _, meta = md.load_sweep(folder)
        except BaseException as exc:
            self.cb_variant.addItem(f"(could not read sweep.json: {exc})")
            return
        for v in meta.get("variants", []):
            stem = md.variant_stem(v)
            self.cb_variant.addItem(f"{md.variant_label(v)}   [{stem}]", stem)
        self._fill_results(folder, meta.get("variants", []))
        self.bt_export1.setEnabled(self.cb_variant.count() > 0
                                   and not (self.worker is not None and self.worker.isRunning()))
        self.bt_rom.setEnabled(self.bt_export1.isEnabled())

    def export_one(self):
        folder = self.ed_sweep.text().strip()
        stem = self.cb_variant.currentData()
        if not folder or not stem:
            return
        if self.worker is not None and self.worker.isRunning():
            QMessageBox.information(self, "Busy", "Wait for the running job to finish.")
            return

        name = self.ed_name.text().strip() or None
        res_dir = self.ed_res.text().strip() or None
        self.res_dir = res_dir

        def job():
            exp_dir, same = md.export_one(folder, stem, name=name, res_dir=res_dir)
            return exp_dir

        self._log(f"\nexporting {stem}...\n")
        self.bt_run.setEnabled(False)
        self.bt_export1.setEnabled(False)
        self.bt_rom.setEnabled(False)
        self.worker = _Worker(None, job)
        self.worker.log.connect(self._log)
        self.worker.done.connect(self._export_done)
        self.worker.start()

    # ---------------- test ROM
    def _tool_path(self, key, found, ask):
        """A path kept between sessions; asked for when it is not found."""
        from PySide6.QtCore import QSettings
        st = QSettings("VDP Studio", "Sweep")
        if not st.value(key, ""):
            # paths kept under the tool's former name
            st.setValue(key, QSettings("MD Background Tools", "Sweep").value(key, "") or "")
        p = found(st.value(key, "") or None)
        if p is None:
            p = ask()
            p = found(p) if p else None
            if p is None:
                return None
        st.setValue(key, p)
        return p

    def test_rom(self):
        folder = self.ed_sweep.text().strip()
        stem = self.cb_variant.currentData()
        if not folder or not stem:
            return
        if self.worker is not None and self.worker.isRunning():
            QMessageBox.information(self, "Busy", "Wait for the running job to finish.")
            return
        sgdk = self._tool_path("sgdk", md.find_sgdk, lambda: QFileDialog.getExistingDirectory(
            self, "SGDK folder (the one with makefile.gen and bin)"))
        if sgdk is None:
            QMessageBox.warning(self, "Test ROM",
                                "SGDK was not found. Install it (github.com/Stephane-D/SGDK) "
                                "and pick the folder that has makefile.gen and bin.")
            return
        blastem = self._tool_path("blastem", md.find_blastem, lambda: QFileDialog.getOpenFileName(
            self, "BlastEm", "", "blastem.exe (blastem.exe);;Programs (*.exe)")[0])
        if blastem is None:
            QMessageBox.warning(self, "Test ROM",
                                "BlastEm was not found. Download it (www.retrodev.com/blastem) "
                                "and pick blastem.exe.")
            return
        name = self.ed_name.text().strip() or None
        res_dir = self.ed_res.text().strip() or None
        self.res_dir = res_dir

        def job():
            exp_dir, same = md.export_one(folder, stem, name=name, res_dir=res_dir)
            rom = md.build_rom(exp_dir, res_dir, sgdk)
            md.open_in_emulator(rom, blastem)
            print(f"  opened in BlastEm: {blastem}")
            return exp_dir

        self._log(f"\nexporting {stem} and building a test ROM...\n")
        self.bt_run.setEnabled(False)
        self.bt_export1.setEnabled(False)
        self.bt_rom.setEnabled(False)
        self.worker = _Worker(None, job)
        self.worker.log.connect(self._log)
        self.worker.done.connect(self._export_done)
        self.worker.start()

    def _export_done(self, ok, out):
        self.bt_run.setEnabled(True)
        self.bt_export1.setEnabled(True)
        self.bt_rom.setEnabled(True)
        if ok and out:
            self.export_dir = out
            self.bt_files.setEnabled(True)
            self._log(f"export written to: {out}\n")
        else:
            self._log(f"export failed: {out}\n")

    def open_files(self):
        if getattr(self, "res_dir", None) and os.path.isdir(self.res_dir):
            QDesktopServices.openUrl(QUrl.fromLocalFile(self.res_dir))
            return
        if self.export_dir and os.path.isdir(self.export_dir):
            res = os.path.join(self.export_dir, "res")
            QDesktopServices.openUrl(QUrl.fromLocalFile(res if os.path.isdir(res)
                                                        else self.export_dir))

    def open_gallery(self):
        if not self.actual_out:
            return
        if getattr(self, "split_dir", ""):
            QDesktopServices.openUrl(QUrl.fromLocalFile(
                os.path.join(self.split_dir, "split.html")))
            return
        p = os.path.join(self.actual_out, "sweep.html")
        if os.path.exists(p):
            QDesktopServices.openUrl(QUrl.fromLocalFile(p))


def main():
    ap = argparse.ArgumentParser(description="md_fundo sweep GUI")
    ap.add_argument("source", nargs="?", default="")
    a = ap.parse_args()
    app = QApplication([sys.argv[0]])
    app.setStyle("Fusion")
    w = SweepWindow(a.source)
    w.show()
    return app.exec()


if __name__ == "__main__":
    import multiprocessing
    multiprocessing.freeze_support()
    sys.exit(main())
