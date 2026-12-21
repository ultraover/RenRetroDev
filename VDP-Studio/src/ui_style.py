# -*- coding: utf-8 -*-
"""The look shared by the windows of VDP Studio (Qt style sheets).

SWEEP_STYLE is the base (the Background window uses it alone). TOOL_STYLE is
the base plus what only the Sprite, Regions and Tile editor windows have:
radio buttons, tables, menus and flat rows of small buttons.

Names a widget can take with setObjectName: title, field, hint, card, foot,
primary (the main button of the window), chip, seg, drop, tool (small button),
canvas (the scroll area around a picture), log.
"""
import ui_icons  # noqa: F401  (registers the arrows, :/vdp/)

SWEEP_STYLE = """
QWidget { background:#17191e; color:#d8dbe2; }
QLabel { background:transparent; }
QLabel#title { font-size:15pt; font-weight:bold; color:#ffffff; }
QLabel#field { font-weight:bold; color:#ffffff; }
QLabel#hint { color:#8a93a6; }
QFrame#card, QFrame#foot { background:#1e2128; border:1px solid #2c313c; border-radius:10px; }
QGroupBox { border:1px solid #2c313c; border-radius:8px; margin-top:12px; padding:8px 6px 6px 6px; }
QGroupBox::title { subcontrol-origin:margin; left:10px; padding:0 4px; color:#9fb3d9; }
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QPlainTextEdit, QListWidget {
    background:#101216; border:1px solid #343a46; border-radius:6px; padding:3px 6px;
    selection-background-color:#3d6fd0; selection-color:#ffffff; }
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus { border-color:#4b7fd6; }
QLineEdit:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled, QComboBox:disabled { color:#5c6370; }
QComboBox::drop-down { border:none; width:20px; }
QComboBox::down-arrow { image:url(:/vdp/down.png); width:9px; height:6px; }
QComboBox::down-arrow:disabled { image:url(:/vdp/down_off.png); }
QSpinBox QLineEdit, QDoubleSpinBox QLineEdit { border:none; background:transparent;
    padding:0 0 0 4px; }
QSpinBox::up-button, QDoubleSpinBox::up-button { subcontrol-origin:border;
    subcontrol-position:top right; width:20px; border:none; background:transparent; }
QSpinBox::down-button, QDoubleSpinBox::down-button { subcontrol-origin:border;
    subcontrol-position:bottom right; width:20px; border:none; background:transparent; }
QSpinBox::up-button:hover, QDoubleSpinBox::up-button:hover,
QSpinBox::down-button:hover, QDoubleSpinBox::down-button:hover { background:#262a33; }
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow { image:url(:/vdp/up.png); width:9px; height:6px; }
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow { image:url(:/vdp/down.png); width:9px; height:6px; }
QSpinBox::up-arrow:disabled, QSpinBox::up-arrow:off, QDoubleSpinBox::up-arrow:disabled,
QDoubleSpinBox::up-arrow:off { image:url(:/vdp/up_off.png); }
QSpinBox::down-arrow:disabled, QSpinBox::down-arrow:off, QDoubleSpinBox::down-arrow:disabled,
QDoubleSpinBox::down-arrow:off { image:url(:/vdp/down_off.png); }
QComboBox QAbstractItemView { background:#101216; selection-background-color:#3d6fd0; }
QPushButton { background:#262a33; border:1px solid #3a404c; border-radius:6px; padding:5px 12px; }
QPushButton:hover { border-color:#4b7fd6; }
QPushButton:disabled { color:#5c6370; border-color:#2c313c; }
QPushButton#primary { background:#3d6fd0; border-color:#3d6fd0; color:#ffffff;
    font-weight:bold; padding:7px 26px; }
QPushButton#primary:hover { background:#4b7fd6; }
QPushButton#primary:disabled { background:#2a3550; color:#8a93a6; }
QPushButton#chip { border-radius:14px; padding:5px 16px; }
QPushButton#chip:checked { background:#24406e; border-color:#4b7fd6; color:#dce8ff; }
QPushButton#seg { padding:5px 18px; border-radius:6px; }
QPushButton#seg:checked { background:#3d6fd0; border-color:#3d6fd0; color:#ffffff; }
QPushButton#drop { border:2px dashed #3a404c; border-radius:10px; color:#8a93a6;
    background:#14161b; padding:8px; }
QPushButton#drop:hover { border-color:#4b7fd6; }
QToolButton#sec { border:none; color:#ffffff; font-weight:bold; padding:6px 2px;
    background:transparent; }
QFrame#strip { background:#3a3420; border:1px solid #665a20; border-radius:6px; }
QFrame#strip QLabel { color:#ffe08a; }
QFrame#strip QPushButton { background:#4a4228; border-color:#8a7a30; color:#ffe9a8; }
QFrame#line { background:#2c313c; max-height:1px; min-height:1px; border:none; }
QTabWidget::pane { border:1px solid #2c313c; border-radius:6px; top:-1px; }
QTabBar::tab { background:#1e2128; color:#8a93a6; padding:6px 16px; border:1px solid #2c313c;
    border-bottom:none; border-top-left-radius:6px; border-top-right-radius:6px; }
QTabBar::tab:selected { background:#262a33; color:#ffffff; }
QCheckBox { spacing:6px; }
QCheckBox::indicator { width:14px; height:14px; border:1px solid #5c6370; border-radius:3px;
    background:#101216; }
QCheckBox::indicator:hover { border-color:#4b7fd6; }
QCheckBox::indicator:checked { background:#3d6fd0; border-color:#7fa8ec; }
QCheckBox::indicator:disabled { border-color:#2c313c; background:#17191e; }
QCheckBox::indicator:checked:disabled { background:#2a3550; }
QScrollBar:vertical { background:#14161b; width:10px; margin:0; border:none; }
QScrollBar:horizontal { background:#14161b; height:10px; margin:0; border:none; }
QScrollBar::handle:vertical { background:#343a46; border-radius:5px; min-height:24px; }
QScrollBar::handle:horizontal { background:#343a46; border-radius:5px; min-width:24px; }
QScrollBar::handle:hover { background:#4b5466; }
QScrollBar::add-line, QScrollBar::sub-line { width:0; height:0; }
QScrollBar::add-page, QScrollBar::sub-page { background:none; }
QScrollArea { border:none; }
QSlider::groove:horizontal { height:4px; background:#343a46; border-radius:2px; }
QSlider::sub-page:horizontal { background:#3d6fd0; border-radius:2px; }
QSlider::handle:horizontal { background:#dce8ff; width:16px; margin:-6px 0; border-radius:8px; }
QToolTip { background:#262a33; color:#d8dbe2; border:1px solid #3a404c; }
"""

TOOL_STYLE = SWEEP_STYLE + """
QRadioButton { spacing:6px; background:transparent; }
QRadioButton::indicator { width:14px; height:14px; border:1px solid #5c6370; border-radius:8px;
    background:#101216; }
QRadioButton::indicator:hover { border-color:#4b7fd6; }
QRadioButton::indicator:checked { width:6px; height:6px; border:5px solid #3d6fd0;
    background:#ffffff; }
QRadioButton::indicator:disabled { border-color:#2c313c; background:#17191e; }
QRadioButton:disabled, QCheckBox:disabled { color:#5c6370; }
QPushButton#tool { padding:5px 9px; }
QPushButton#tool::menu-indicator { image:none; width:0; }
QPushButton:pressed { background:#1e2128; }
QListWidget::item { padding:4px 4px; border-radius:4px; }
QListWidget::item:selected { background:#24406e; color:#ffffff; }
QTableWidget { background:#101216; border:1px solid #343a46; border-radius:6px;
    gridline-color:#2c313c; selection-background-color:#24406e; selection-color:#ffffff; }
QHeaderView { background:#1e2128; }
QHeaderView::section { background:#1e2128; color:#9fb3d9; border:none;
    border-right:1px solid #2c313c; border-bottom:1px solid #2c313c; padding:5px 8px; }
QMenu { background:#1e2128; border:1px solid #3a404c; padding:4px; }
QMenu::item { padding:6px 18px 6px 10px; border-radius:4px; }
QMenu::item:selected { background:#24406e; color:#ffffff; }
QMenu::item:disabled { color:#5c6370; }
QMenu::separator { height:1px; background:#2c313c; margin:4px 6px; }
QScrollArea#canvas { background:#101216; border:1px solid #2c313c; border-radius:6px; }
QPlainTextEdit#log { font-family:Consolas,monospace; }
"""

GOOD = "#7fd18b"        # a status line when all is well ...
BAD = "#ff7a7a"         # ... and when something is wrong
