# -*- coding: utf-8 -*-
"""VDP Studio: one start screen for the tools.

    python tools/md_tools.py            start screen
    python tools/md_tools.py --run X    run one tool directly
                                        (X = sweep-gui, sweep-console, regions,
                                         sprite-gui, sprite-console, tile-editor,
                                         enhance;
                                         background-gui and background-console
                                         still run, but are off the start
                                         screen: the sweep does what they did)

Each choice starts the tool in its own process (its own window or console),
so the start screen stays open and several tools can run side by side. In
the frozen .exe the process re-runs this same .exe with --run; the console
tools get a console of their own (the .exe itself has none).
"""
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SWEEP_DIR = os.environ.get("MD_SWEEP_DIR", HERE)
for _d in (HERE, SWEEP_DIR):
    if _d and os.path.isdir(_d) and _d not in sys.path:
        sys.path.insert(0, _d)

VERSION = "3.0"


TITLE = "VDP Studio"
AUTHOR = "by RenRetroDev"

TOOLS = [
    ("sweep-gui", "Background",
     "Convert a picture into Mega Drive tiles, with a few choices (Basic) or every "
     "control (Advanced). Compare the results side by side, export the one you "
     "like (.res, palettes, map) or test it in BlastEm."),
    ("sweep-console", "Sweep · console",
     "The sweep from the command line: every option as a flag, or drag an "
     "image into the window for the default grid."),
    ("regions", "Regions",
     "Mark parts of a picture (the sky, the ground, a building) to convert them "
     "with their own dither, dots and shadow rule. The Sweep uses the marks; "
     "the rest of the picture follows it."),
    ("sprite-gui", "Sprite",
     "Convert the frames of a character in one go: one shared palette, the "
     "dithers compared animated, and an SGDK sprite sheet (.png, .pal, .res)."),
    ("sprite-console", "Sprite · console",
     "The sprite converter from the command line, or drag a folder of frames "
     "into the window."),
    ("enhance", "Enhance",
     "Give simple 8-bit art richer colours and volume: a sky gradient, light and "
     "shade on every shape, warm light and cool shade, coloured outlines. Then "
     "open it in the Sweep."),
    ("tile-editor", "Tile editor",
     "Open an export and work on its 8×8 tiles: move, mirror, priority, pixels "
     "and palettes, and see where each tile is used. Saving updates the image, "
     "the map and the preview."),
]


# --------------------------------------------------------------------------
# console for the frozen windowed .exe
# --------------------------------------------------------------------------
def _attach_console():
    """Give this process a console of its own and route stdio to it."""
    if sys.platform != "win32":
        return
    import ctypes
    k = ctypes.windll.kernel32
    if not k.GetConsoleWindow():
        k.AllocConsole()
        k.SetConsoleTitleW(TITLE)
    try:
        sys.stdout = open("CONOUT$", "w", encoding="utf-8", errors="replace", buffering=1)
        sys.stderr = sys.stdout
        sys.stdin = open("CONIN$", "r", encoding="utf-8", errors="replace")
    except OSError:
        pass
    try:
        k.SetConsoleOutputCP(65001)
    except Exception:
        pass


def run_tool(name, extra):
    """Run one tool in THIS process."""
    if name in ("background-console", "sweep-console", "sprite-console"):
        _attach_console()
        os.environ["MD_TOOLS_NO_HANDOFF"] = "1"
        sys.argv = [sys.argv[0]] + list(extra)
        if name == "background-console":
            import md_fundo_v2 as tool
        elif name == "sprite-console":
            import md_sprite as tool
        else:
            import md_fundo_sweep_v2 as tool
        try:
            rc = tool.main()
        except SystemExit as exc:
            rc = exc.code if isinstance(exc.code, int) else 0
        return rc or 0
    sys.argv = [sys.argv[0]] + list(extra)
    if name == "background-gui":
        import md_fundo_gui_v2 as gui
        return gui.main()
    if name == "sweep-gui":
        import sweep_gui_v2 as gui
        return gui.main()
    if name == "sprite-gui":
        import sprite_gui as gui
        return gui.main()
    if name == "tile-editor":
        import md_tile_editor as gui
        return gui.main()
    if name == "regions":
        import regions_gui as gui
        return gui.main()
    if name == "enhance":
        import enhance_gui as gui
        return gui.main()
    raise SystemExit(f"unknown tool: {name}")


def launch(name):
    """Start one tool in a new process."""
    if getattr(sys, "frozen", False):
        cmd = [sys.executable, "--run", name]
    else:
        cmd = [sys.executable, os.path.abspath(__file__), "--run", name]
    flags = 0
    if sys.platform == "win32" and name.endswith("console") and not getattr(sys, "frozen", False):
        flags = subprocess.CREATE_NEW_CONSOLE
    subprocess.Popen(cmd, creationflags=flags, cwd=os.getcwd())


# --------------------------------------------------------------------------
# start screen
# --------------------------------------------------------------------------
# v2.22: the four tools as big cards; the console versions are off the start
# screen (they still run with --run sweep-console / sprite-console)
MAIN_TOOLS = ("sweep-gui", "sprite-gui", "regions", "tile-editor")
CARD_W = 420
STYLE = """
QWidget { background:#17191e; color:#d8dbe2; font-size:10pt; }
QLabel { background:transparent; }
QLabel#title { font-size:20pt; font-weight:bold; color:#ffffff; }
QLabel#sub, QLabel#more { color:#8a93a6; }
QLabel#by { color:#5c6475; font-size:8pt; }
QPushButton { background:#1e2128; border:1px solid #2c313c; border-radius:12px;
              padding:16px; text-align:left; }
QPushButton:hover { background:#252a35; border-color:#4b7fd6; }
QPushButton#small { border-radius:6px; padding:6px 14px; text-align:center;
                    background:#22262f; border-color:#343a46; }
QLabel#name { font-size:14pt; font-weight:bold; color:#7fb4ff; }
QLabel#desc { color:#b8bfcc; font-size:10.5pt; }
"""


def start_screen():
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import (QApplication, QGridLayout, QHBoxLayout, QLabel,
                                   QPushButton, QVBoxLayout, QWidget)

    app = QApplication(sys.argv[:1])
    app.setStyle("Fusion")
    app.setStyleSheet(STYLE)
    w = QWidget()
    w.setWindowTitle(TITLE)
    root = QVBoxLayout(w)
    root.setContentsMargins(24, 20, 24, 20)
    root.setSpacing(10)
    t = QLabel(TITLE)
    t.setObjectName("title")
    root.addWidget(t)
    s = QLabel(f"Mega Drive / Genesis graphics tools · {VERSION} · "
               "choose a tool (each one opens in its own window)")
    s.setObjectName("sub")
    s.setWordWrap(True)
    root.addWidget(s)
    grid = QGridLayout()
    grid.setSpacing(14)
    main = [t for t in TOOLS if t[0] in MAIN_TOOLS]
    cards = []
    for i, (key, name, desc) in enumerate(main):
        b = QPushButton()
        b.setCursor(Qt.PointingHandCursor)
        lay = QVBoxLayout(b)
        lay.setContentsMargins(18, 14, 18, 14)
        lay.setSpacing(8)
        n = QLabel(name)
        n.setObjectName("name")
        # a little more room between the lines of the description
        d = QLabel(f'<div style="line-height:125%">{desc}</div>')
        d.setObjectName("desc")
        d.setWordWrap(True)
        d.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        for lb in (n, d):
            lb.setAttribute(Qt.WA_TransparentForMouseEvents)
            lay.addWidget(lb)
        lay.addStretch(1)
        cards.append((b, n, d))
        b.clicked.connect(lambda _=False, k=key: launch(k))
        if i == len(main) - 1 and len(main) % 2:
            grid.addWidget(b, i // 2, 0, 1, 2)     # the odd last one spans both
        else:
            grid.addWidget(b, i // 2, i % 2)
    # a button does not grow with the text inside it: the cards take the
    # height of the longest description
    need = 0
    for b, n, d in cards:
        n.ensurePolished()
        d.ensurePolished()
        need = max(need, 14 + n.sizeHint().height() + 8 + d.heightForWidth(CARD_W - 40) + 18)
    for b, _n, _d in cards:
        b.setMinimumSize(CARD_W, need)
    root.addLayout(grid)
    root.addStretch(1)
    by = QLabel(AUTHOR)
    by.setObjectName("by")
    by.setAlignment(Qt.AlignRight)
    root.addWidget(by)
    w.resize(2 * CARD_W + 62, 100)      # as tall as the cards need
    w.show()
    return app.exec()


def main():
    # the sweep runs its variants in worker processes; in the frozen .exe each
    # worker re-runs this .exe, and freeze_support hands it to multiprocessing
    import multiprocessing
    multiprocessing.freeze_support()
    args = sys.argv[1:]
    if len(args) >= 2 and args[0] == "--run":
        return run_tool(args[1], args[2:])
    return start_screen()


if __name__ == "__main__":
    sys.exit(main())
