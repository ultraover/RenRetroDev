# -*- coding: utf-8 -*-
"""Enhance window: richer colours and volume for simple 8-bit art.

    python enhance_gui.py [picture]

Open or drop a picture (a screenshot blown up 2x or 3x is brought back to its
own pixels), move the few controls and compare before and after side by side.
Save the result, or open it in the Sweep to turn it into Mega Drive tiles.
"""
import argparse
import os
import subprocess
import sys
import time

import numpy as np
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QFileDialog, QFrame,
                               QGridLayout, QHBoxLayout, QLabel, QMessageBox, QPushButton,
                               QScrollArea, QSlider, QSpinBox, QVBoxLayout, QWidget)

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import md_enhance as en  # noqa: E402

IMAGE_EXT = (".png", ".bmp", ".gif", ".jpg", ".jpeg", ".tga", ".webp")

STYLE = """
QWidget { background:#17191e; color:#d8dbe2; }
QLabel { background:transparent; }
QLabel#title { font-size:15pt; font-weight:bold; color:#ffffff; }
QLabel#field { font-weight:bold; color:#ffffff; }
QLabel#hint { color:#8a93a6; }
QLabel#pane { color:#9fb3d9; font-weight:bold; }
QFrame#card { background:#1e2128; border:1px solid #2c313c; border-radius:10px; }
QComboBox, QSpinBox { background:#101216; border:1px solid #343a46; border-radius:6px;
    padding:3px 6px; selection-background-color:#3d6fd0; }
QComboBox QAbstractItemView { background:#101216; selection-background-color:#3d6fd0; }
QPushButton { background:#262a33; border:1px solid #3a404c; border-radius:6px; padding:5px 12px; }
QPushButton:hover { border-color:#4b7fd6; }
QPushButton:disabled { color:#5c6370; border-color:#2c313c; }
QPushButton#primary { background:#3d6fd0; border-color:#3d6fd0; color:#ffffff;
    font-weight:bold; padding:7px 20px; }
QPushButton#primary:hover { background:#4b7fd6; }
QPushButton#primary:disabled { background:#2a3550; color:#8a93a6; }
QCheckBox { spacing:6px; background:transparent; }
QCheckBox::indicator { width:14px; height:14px; border:1px solid #5c6370; border-radius:3px;
    background:#101216; }
QCheckBox::indicator:checked { background:#3d6fd0; border-color:#7fa8ec; }
QCheckBox::indicator:disabled { border-color:#2c313c; background:#17191e; }
QSlider::groove:horizontal { height:4px; background:#343a46; border-radius:2px; }
QSlider::sub-page:horizontal { background:#3d6fd0; border-radius:2px; }
QSlider::handle:horizontal { background:#dce8ff; width:16px; margin:-6px 0; border-radius:8px; }
QScrollArea { border:1px solid #2c313c; border-radius:6px; background:#101216; }
QScrollBar:vertical { background:#14161b; width:10px; border:none; }
QScrollBar:horizontal { background:#14161b; height:10px; border:none; }
QScrollBar::handle:vertical, QScrollBar::handle:horizontal { background:#343a46; border-radius:5px; }
QScrollBar::add-line, QScrollBar::sub-line { width:0; height:0; }
QToolTip { background:#262a33; color:#d8dbe2; border:1px solid #3a404c; }
"""


def to_pixmap(rgba, zoom):
    rgba = np.ascontiguousarray(rgba, np.uint8)
    h, w = rgba.shape[:2]
    # transparency shows as a dark checkerboard
    bg = np.where(((np.indices((h, w)).sum(0) // 4) % 2)[..., None] == 0, 40, 56).astype(np.uint8)
    a = rgba[..., 3:4].astype(np.float32) / 255.0
    rgb = (rgba[..., :3] * a + bg * (1 - a)).astype(np.uint8)
    rgb = np.ascontiguousarray(rgb)
    img = QImage(rgb.data, w, h, 3 * w, QImage.Format_RGB888).copy()
    return QPixmap.fromImage(img).scaled(max(1, int(w * zoom)), max(1, int(h * zoom)),
                                         Qt.IgnoreAspectRatio, Qt.FastTransformation)


class EnhanceWindow(QWidget):
    def __init__(self, source=""):
        super().__init__()
        self.setWindowTitle("VDP Studio · Enhance")
        self.setStyleSheet(STYLE)
        self.setAcceptDrops(True)
        self.resize(1240, 760)
        self.path = ""
        self.src = None          # RGBA, its own pixels
        self.scale = 1
        self.out = None
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(180)
        self.timer.timeout.connect(self.render)

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 10, 14, 10)
        head = QHBoxLayout()
        t = QLabel("Enhance")
        t.setObjectName("title")
        head.addWidget(t)
        sub = QLabel("richer colours and volume for simple 8-bit art, ready for the Sweep")
        sub.setObjectName("hint")
        head.addSpacing(10)
        head.addWidget(sub)
        head.addStretch(1)
        root.addLayout(head)

        body = QHBoxLayout()
        body.setSpacing(12)
        root.addLayout(body, 1)

        # the two panes
        panes = QGridLayout()
        panes.setSpacing(8)
        self.lb_before_t = QLabel("Before")
        self.lb_before_t.setObjectName("pane")
        self.lb_after_t = QLabel("After")
        self.lb_after_t.setObjectName("pane")
        panes.addWidget(self.lb_before_t, 0, 0)
        panes.addWidget(self.lb_after_t, 0, 1)
        self.view_before = QLabel("Drop a picture here\nor click Open…")
        self.view_after = QLabel("")
        self.scrolls = []
        for col, v in ((0, self.view_before), (1, self.view_after)):
            v.setAlignment(Qt.AlignCenter)
            v.setStyleSheet("color:#8a93a6; background:#101216;")
            sc = QScrollArea()
            sc.setWidget(v)
            sc.setWidgetResizable(True)
            sc.setAlignment(Qt.AlignCenter)
            panes.addWidget(sc, 1, col)
            self.scrolls.append(sc)
        # the two panes scroll together
        for a, b in ((0, 1), (1, 0)):
            for get in (lambda s: s.horizontalScrollBar(), lambda s: s.verticalScrollBar()):
                get(self.scrolls[a]).valueChanged.connect(get(self.scrolls[b]).setValue)
        panes.setRowStretch(1, 1)
        body.addLayout(panes, 1)

        # the controls
        card = QFrame()
        card.setObjectName("card")
        card.setFixedWidth(320)
        cl = QVBoxLayout(card)
        cl.setContentsMargins(14, 12, 14, 12)
        cl.setSpacing(8)
        bo = QPushButton("Open picture…")
        bo.clicked.connect(self.browse)
        cl.addWidget(bo)
        self.lb_src = QLabel("No picture yet.")
        self.lb_src.setObjectName("hint")
        self.lb_src.setWordWrap(True)
        cl.addWidget(self.lb_src)
        cl.addSpacing(6)

        def field(text, tip):
            lb = QLabel(text)
            lb.setObjectName("field")
            lb.setToolTip(tip)
            cl.addWidget(lb)
            return lb

        field("Light from", "The side the light comes from: that side of every shape gets "
              "lighter, the other side darker.")
        self.cb_light = QComboBox()
        for k, name in (("top-left", "Top left"), ("top", "Top"), ("top-right", "Top right")):
            self.cb_light.addItem(name, k)
        self.cb_light.currentIndexChanged.connect(self.changed)
        cl.addWidget(self.cb_light)

        def slider(text, tip, value):
            row = QHBoxLayout()
            lb = QLabel(text)
            lb.setObjectName("field")
            lb.setToolTip(tip)
            row.addWidget(lb)
            row.addStretch(1)
            val = QLabel(f"{value}%")
            val.setObjectName("hint")
            row.addWidget(val)
            cl.addLayout(row)
            s = QSlider(Qt.Horizontal)
            s.setRange(0, 100)
            s.setValue(value)
            s.setToolTip(tip)
            s.valueChanged.connect(lambda v, l=val: l.setText(f"{v}%"))
            s.valueChanged.connect(self.changed)
            cl.addWidget(s)
            return s

        self.sl_volume = slider("Volume", "How much light and shade the flat areas get. "
                                "0 = flat, as the picture is.", en.DEFAULTS["volume"])
        self.sl_warmth = slider("Warm light, cool shade",
                                "How much the shade turns towards blue and the light "
                                "towards yellow. 0 = only lighter and darker.",
                                en.DEFAULTS["warmth"])
        field("Tones", "How many tones each colour gets on each side (light and shade).")
        self.cb_steps = QComboBox()
        self.cb_steps.addItem("2 lighter + 2 darker", 2)
        self.cb_steps.addItem("3 lighter + 3 darker", 3)
        self.cb_steps.addItem("1 lighter + 1 darker", 1)
        self.cb_steps.currentIndexChanged.connect(self.changed)
        cl.addWidget(self.cb_steps)

        skyrow = QHBoxLayout()
        self.ck_sky = QCheckBox("Sky gradient, bands:")
        self.ck_sky.setToolTip("The big flat area at the top becomes a gradient in bands, "
                               "darker at the top. Off for sprites with transparency.")
        self.ck_sky.setChecked(True)
        self.ck_sky.toggled.connect(self.changed)
        skyrow.addWidget(self.ck_sky)
        self.sp_bands = QSpinBox()
        self.sp_bands.setRange(2, 12)
        self.sp_bands.setValue(en.DEFAULTS["sky_bands"])
        self.sp_bands.valueChanged.connect(self.changed)
        skyrow.addWidget(self.sp_bands)
        skyrow.addStretch(1)
        cl.addLayout(skyrow)
        self.ck_outline = QCheckBox("Coloured outline")
        self.ck_outline.setToolTip("A black outline takes a very dark tone of the area it "
                                   "surrounds (dark green around grass, dark brown around "
                                   "bricks).")
        self.ck_outline.setChecked(True)
        self.ck_outline.toggled.connect(self.changed)
        cl.addWidget(self.ck_outline)
        self.ck_dots = QCheckBox("Dots between tones")
        self.ck_dots.setToolTip("A fine checkerboard where one tone meets the next, instead "
                                "of a clean step.")
        self.ck_dots.toggled.connect(self.changed)
        cl.addWidget(self.ck_dots)
        self.ck_md = QCheckBox("Mega Drive colours")
        self.ck_md.setToolTip("Every colour is one the Mega Drive can show, picked so the "
                              "hue holds from tone to tone: the Sweep keeps the result as "
                              "it is.")
        self.ck_md.setChecked(True)
        self.ck_md.toggled.connect(self.changed)
        cl.addWidget(self.ck_md)
        br = QPushButton("Back to the defaults")
        br.clicked.connect(self.reset)
        cl.addWidget(br)

        cl.addSpacing(8)
        zr = QHBoxLayout()
        zl = QLabel("Zoom")
        zl.setObjectName("field")
        zr.addWidget(zl)
        self.cb_zoom = QComboBox()
        self.cb_zoom.addItem("Fit", 0)
        for z in (1, 2, 3, 4, 6):
            self.cb_zoom.addItem(f"{z}x", z)
        self.cb_zoom.setCurrentIndex(0)
        self.cb_zoom.currentIndexChanged.connect(self.show_images)
        zr.addWidget(self.cb_zoom)
        zr.addStretch(1)
        cl.addLayout(zr)
        cl.addStretch(1)
        self.lb_stats = QLabel("")
        self.lb_stats.setObjectName("hint")
        self.lb_stats.setWordWrap(True)
        cl.addWidget(self.lb_stats)
        self.bt_save = QPushButton("Save PNG…")
        self.bt_save.clicked.connect(self.save_as)
        cl.addWidget(self.bt_save)
        self.bt_sweep = QPushButton("Open in the Sweep")
        self.bt_sweep.setObjectName("primary")
        self.bt_sweep.setToolTip("Saves the result next to the picture (name_enhanced.png) "
                                 "and opens it in the Sweep window.")
        self.bt_sweep.clicked.connect(self.to_sweep)
        cl.addWidget(self.bt_sweep)
        body.addWidget(card)
        self._enable(False)
        if source:
            self.open(source)

    # ---------------------------------------------------------------- state
    def _enable(self, on):
        self.bt_save.setEnabled(on)
        self.bt_sweep.setEnabled(on)

    def options(self):
        return dict(light=self.cb_light.currentData(), volume=self.sl_volume.value(),
                    warmth=self.sl_warmth.value(), steps=self.cb_steps.currentData(),
                    sky=self.ck_sky.isChecked(), sky_bands=self.sp_bands.value(),
                    outline=self.ck_outline.isChecked(), md_colours=self.ck_md.isChecked(),
                    dots=self.ck_dots.isChecked())

    def reset(self):
        d = en.DEFAULTS
        widgets = (self.cb_light, self.sl_volume, self.sl_warmth, self.cb_steps, self.ck_sky,
                   self.sp_bands, self.ck_outline, self.ck_md, self.ck_dots)
        for wd in widgets:
            wd.blockSignals(True)
        self.cb_light.setCurrentIndex(self.cb_light.findData(d["light"]))
        self.sl_volume.setValue(d["volume"])
        self.sl_warmth.setValue(d["warmth"])
        self.cb_steps.setCurrentIndex(self.cb_steps.findData(d["steps"]))
        self.ck_sky.setChecked(bool(d["sky"] and (self.src is None
                                     or (self.src[..., 3] == 255).all())))
        self.sp_bands.setValue(d["sky_bands"])
        self.ck_outline.setChecked(d["outline"])
        self.ck_md.setChecked(d["md_colours"])
        self.ck_dots.setChecked(d["dots"])
        for wd in widgets:
            wd.blockSignals(False)
        # the value labels of the sliders follow their signal
        self.sl_volume.valueChanged.emit(self.sl_volume.value())
        self.sl_warmth.valueChanged.emit(self.sl_warmth.value())
        self.changed()

    def changed(self, *_):
        self.sp_bands.setEnabled(self.ck_sky.isChecked())
        if self.src is not None:
            self.timer.start()

    # ---------------------------------------------------------------- files
    def browse(self):
        p, _ = QFileDialog.getOpenFileName(self, "Picture", os.path.dirname(self.path),
                                           "Pictures (*.png *.bmp *.gif *.jpg *.jpeg *.tga "
                                           "*.webp)")
        if p:
            self.open(p)

    def open(self, path):
        try:
            rgba = en.load(path)
        except Exception as exc:
            QMessageBox.warning(self, "Enhance", f"Could not open the picture:\n{exc}")
            return
        self.src, self.scale = en.to_native(rgba)
        self.path = path
        h, w = self.src.shape[:2]
        transp = not (self.src[..., 3] == 255).all()
        self.ck_sky.blockSignals(True)
        self.ck_sky.setChecked(not transp)
        self.ck_sky.blockSignals(False)
        txt = f"{os.path.basename(path)}\n{w}×{h} px"
        if self.scale > 1:
            txt += f" (the screenshot was {self.scale}x: brought back to its own pixels)"
        if transp:
            txt += "\nhas transparency: the sky gradient starts off"
        self.lb_src.setText(txt)
        self._enable(True)
        self.render()

    def render(self):
        if self.src is None:
            return
        QApplication.setOverrideCursor(Qt.WaitCursor)
        t0 = time.time()
        try:
            self.out, st = en.enhance(self.src, **self.options())
        finally:
            QApplication.restoreOverrideCursor()
        self.lb_stats.setText(f"{st['colours_in']} colours → {st['colours_out']} colours"
                              f"{' · sky gradient' if st['sky'] else ''} · "
                              f"{st['shaded']} areas with volume · {time.time() - t0:.1f} s")
        self.show_images()

    def show_images(self, *_):
        if self.src is None:
            return
        z = self.cb_zoom.currentData()
        if not z:              # fit: as big as the pane holds
            h, w = self.src.shape[:2]
            vp = self.scrolls[0].viewport().size()
            z = max(0.25, min((vp.width() - 4) / w, (vp.height() - 4) / h))
        self.view_before.setPixmap(to_pixmap(self.src, z))
        if self.out is not None:
            self.view_after.setPixmap(to_pixmap(self.out, z))

    def _target(self):
        base = os.path.splitext(self.path)[0] + "_enhanced"
        p, n = base + ".png", 2
        while os.path.exists(p):
            p, n = f"{base}{n}.png", n + 1
        return p

    def save_as(self):
        if self.out is None:
            return
        p, _ = QFileDialog.getSaveFileName(self, "Save the enhanced picture", self._target(),
                                           "PNG (*.png)")
        if p:
            if not p.lower().endswith(".png"):
                p += ".png"
            en.save(self.out, p)
            self.lb_stats.setText(self.lb_stats.text() + f"\nsaved: {os.path.basename(p)}")

    def to_sweep(self):
        if self.out is None:
            return
        p = self._target()
        try:
            en.save(self.out, p)
        except OSError:
            docs = os.path.join(os.path.expanduser("~"), "Documents")
            p = os.path.join(docs, os.path.basename(p))
            en.save(self.out, p)
        if getattr(sys, "frozen", False):
            cmd = [sys.executable, "--run", "sweep-gui", p]
        else:
            tools = os.path.join(os.path.dirname(os.path.abspath(__file__)), "md_tools.py")
            cmd = [sys.executable, tools, "--run", "sweep-gui", p]
        subprocess.Popen(cmd, cwd=os.path.dirname(p))
        self.lb_stats.setText(self.lb_stats.text() + f"\nsaved and sent to the Sweep: "
                              f"{os.path.basename(p)}")

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if self.src is not None and not self.cb_zoom.currentData():
            QTimer.singleShot(0, self.show_images)

    # ---------------------------------------------------------------- drop
    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls() and any(
                u.toLocalFile().lower().endswith(IMAGE_EXT) for u in e.mimeData().urls()):
            e.acceptProposedAction()

    def dropEvent(self, e):
        for u in e.mimeData().urls():
            p = u.toLocalFile()
            if p.lower().endswith(IMAGE_EXT):
                self.open(p)
                break


def main():
    ap = argparse.ArgumentParser(description="VDP Studio enhance window")
    ap.add_argument("source", nargs="?", default="")
    a = ap.parse_args()
    app = QApplication([sys.argv[0]])
    app.setStyle("Fusion")
    w = EnhanceWindow(a.source)
    w.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
