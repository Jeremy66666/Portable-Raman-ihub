"""Compact Qt-style grayscale widgets. The spectrum owns the only accent color."""
from pathlib import Path
from tkinter import ttk

FAMILY = "Times New Roman"
SMALL = (FAMILY, -13, "normal")
BASE = (FAMILY, -14, "normal")
LARGE = (FAMILY, -16, "normal")
CHART_TITLE = (FAMILY, -19, "normal")
INK = "#101010"
PAPER = "#ffffff"
PANEL = "#f0f0f0"
EDGE = "#ababab"
MUTED = "#606060"
DISABLED = "#777777"
SELECTION = "#dedede"


def configure(root):
    root.configure(background=PANEL)
    root.option_add("*Font", BASE)
    root.option_add("*Background", PANEL)
    root.option_add("*Foreground", INK)
    root.option_add("*selectBackground", SELECTION)
    root.option_add("*selectForeground", INK)
    root.option_add("*inactiveSelectBackground", "#dcdcdc")
    root.option_add("*Listbox.background", PAPER)
    icon = Path(__file__).with_name("raman.ico")
    if icon.is_file():
        root.iconbitmap(default=str(icon))

    style = ttk.Style(root)
    style.theme_use("clam")
    style.configure(".", background=PANEL, foreground=INK, font=BASE,
                    bordercolor=EDGE, darkcolor=EDGE, lightcolor=PAPER,
                    focuscolor=INK, troughcolor="#e6e6e6", selectbackground=SELECTION,
                    selectforeground=INK, fieldbackground=PAPER, insertcolor=INK,
                    arrowcolor=INK)
    style.map(".", background=[("disabled", PANEL), ("active", PANEL)],
              foreground=[("disabled", DISABLED)], selectbackground=[("!focus", SELECTION)],
              selectforeground=[("!focus", INK)])
    style.configure("TLabelframe.Label", font=BASE)
    style.configure("Alert.TLabel", foreground=INK, background="#fafafa", padding=(6, 2),
                    borderwidth=1, bordercolor=EDGE, relief="solid")
    style.configure("TButton", padding=(7, 3), width=-1, relief="raised",
                    background="#fafafa", darkcolor="#fafafa", bordercolor="#bcbcbc")
    face = [("disabled", PANEL), ("pressed", "#d4d4d4"), ("active", "#e7e7e7")]
    outline = [("disabled", "#cccccc"), ("focus", INK), ("active", MUTED)]
    style.map("TButton", background=face, lightcolor=face, darkcolor=face, bordercolor=outline)
    for name in ("TCombobox", "TEntry"):
        style.configure(name, padding=4, lightcolor=PAPER, darkcolor=PAPER)
        style.map(name, fieldbackground=[("disabled", PANEL), ("readonly", PAPER)],
                  background=face, foreground=[("disabled", DISABLED), ("readonly", INK)],
                  bordercolor=outline, lightcolor=[("focus", PAPER)], darkcolor=[("focus", PAPER)],
                  selectbackground=[("readonly", PAPER), ("!focus", SELECTION)],
                  selectforeground=[("readonly", INK), ("!focus", INK)],
                  arrowcolor=[("disabled", DISABLED), ("!disabled", INK)])
    style.configure("TCheckbutton", indicatorbackground=PAPER, indicatorforeground=INK)
    style.map("TCheckbutton", indicatorbackground=[("disabled", PANEL), ("pressed", "#d4d4d4"),
                                                  ("!disabled", PAPER)],
              indicatorforeground=[("disabled", DISABLED), ("!disabled", INK)],
              bordercolor=outline, background=[("active", PANEL)])
    style.configure("Horizontal.TProgressbar", background="#c4c4c4", lightcolor="#d6d6d6",
                    darkcolor="#bcbcbc", bordercolor=EDGE, troughcolor=PAPER, thickness=9)
    style.configure("TScrollbar", background="#dedede", arrowsize=14,
                    lightcolor="#dedede", darkcolor="#dedede", troughcolor=PANEL)
    style.map("TScrollbar", background=[("pressed", EDGE), ("active", "#c7c7c7")],
              arrowcolor=[("disabled", DISABLED), ("!disabled", INK)])
