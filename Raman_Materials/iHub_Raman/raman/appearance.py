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


def configure(root):
    root.configure(background=PANEL)
    root.option_add("*Font", BASE)
    root.option_add("*Background", PANEL)
    root.option_add("*Foreground", INK)
    root.option_add("*selectBackground", INK)
    root.option_add("*selectForeground", PAPER)
    root.option_add("*inactiveSelectBackground", "#dcdcdc")
    root.option_add("*Listbox.background", PAPER)
    icon = Path(__file__).with_name("raman.ico")
    if icon.is_file():
        root.iconbitmap(default=str(icon))

    style = ttk.Style(root)
    style.theme_use("clam")
    style.configure(".", background=PANEL, foreground=INK, font=BASE,
                    bordercolor=EDGE, darkcolor=EDGE, lightcolor=PAPER,
                    focuscolor=INK, troughcolor="#e6e6e6", selectbackground=INK,
                    selectforeground=PAPER, fieldbackground=PAPER, insertcolor=INK,
                    arrowcolor=INK)
    style.map(".", background=[("disabled", PANEL), ("active", PANEL)],
              foreground=[("disabled", DISABLED)], selectbackground=[("!focus", MUTED)],
              selectforeground=[("!focus", PAPER)])
    style.configure("TLabelframe.Label", font=BASE)
    style.configure("Alert.TLabel", foreground=PAPER, background=INK, padding=(3, 0))
    style.configure("TButton", padding=(7, 3), width=-1, relief="raised",
                    background="#fafafa", darkcolor="#fafafa", bordercolor="#bcbcbc")
    face = [("disabled", PANEL), ("pressed", "#d4d4d4"), ("active", "#e7e7e7")]
    outline = [("disabled", "#cccccc"), ("focus", INK), ("active", MUTED)]
    style.map("TButton", background=face, lightcolor=face, darkcolor=face, bordercolor=outline)
    style.configure("Stop.TButton", foreground=PAPER, background=INK, bordercolor=INK,
                    darkcolor=INK, lightcolor=INK, focuscolor=PAPER, padding=(11, 3))
    reverse = [("disabled", DISABLED), ("pressed", "#505050"), ("active", "#323232"),
               ("!disabled", INK)]
    style.map("Stop.TButton", background=reverse, darkcolor=reverse,
              lightcolor=reverse, bordercolor=reverse, foreground=[("!disabled", PAPER)])
    for name in ("TCombobox", "TEntry"):
        style.configure(name, padding=4, lightcolor=PAPER, darkcolor=PAPER)
        style.map(name, fieldbackground=[("disabled", PANEL), ("readonly", PAPER)],
                  background=face, foreground=[("disabled", DISABLED), ("readonly", INK)],
                  bordercolor=outline, lightcolor=[("focus", PAPER)], darkcolor=[("focus", PAPER)],
                  selectbackground=[("readonly", PAPER), ("!focus", MUTED)],
                  selectforeground=[("readonly", INK), ("!focus", PAPER)],
                  arrowcolor=[("disabled", DISABLED), ("!disabled", INK)])
    style.configure("TCheckbutton", indicatorbackground=PAPER, indicatorforeground=INK)
    style.map("TCheckbutton", indicatorbackground=[("disabled", PANEL), ("pressed", "#d4d4d4"),
                                                  ("!disabled", PAPER)],
              indicatorforeground=[("disabled", DISABLED), ("!disabled", INK)],
              bordercolor=outline, background=[("active", PANEL)])
    style.configure("Horizontal.TProgressbar", background=INK, lightcolor=INK,
                    darkcolor=INK, bordercolor=EDGE, troughcolor=PAPER, thickness=12)
    style.configure("TScrollbar", background="#dedede", arrowsize=14,
                    lightcolor="#dedede", darkcolor="#dedede", troughcolor=PANEL)
    style.map("TScrollbar", background=[("pressed", EDGE), ("active", "#c7c7c7")],
              arrowcolor=[("disabled", DISABLED), ("!disabled", INK)])
