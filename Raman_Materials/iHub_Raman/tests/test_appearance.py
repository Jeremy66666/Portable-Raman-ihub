"""Offline checks of widgets, including focused and disabled controls."""
import tkinter as tk
from tkinter import ttk
import unittest
from unittest.mock import patch

from raman.controller import Controller
from station import Station


class AppearanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = tk.Tk()
        cls.root.withdraw()
        cls.addClassCleanup(cls.root.destroy)
        cls.ui = Station(cls.root, Controller())
        cls.style = ttk.Style(cls.root)
        cls.root.update_idletasks()

    def gray(self, color):
        if color:
            self.assertEqual(len(set(self.root.winfo_rgb(color))), 1, str(color))

    def regular(self, font):
        self.assertEqual(self.root.tk.call("font", "actual", font, "-family"), "Times New Roman")
        self.assertEqual(self.root.tk.call("font", "actual", font, "-weight"), "normal")

    def test_theme(self):
        options = ("background foreground fieldbackground selectbackground selectforeground "
                   "bordercolor focuscolor lightcolor darkcolor troughcolor arrowcolor "
                   "indicatorbackground indicatorforeground").split()
        for name in ("TLabel", "Alert.TLabel", "TButton", "TEntry", "TCombobox",
                     "TCheckbutton", "TLabelframe.Label", "Vertical.TScrollbar", "Horizontal.TProgressbar"):
            self.regular(self.style.lookup(name, "font"))
            for state in ((), ("pressed",), ("active",), ("focus",), ("disabled",),
                          ("selected",), ("readonly","focus")):
                with self.subTest(widget=name, state=state):
                    for item in options:
                        self.gray(self.style.lookup(name, item, state))
    def test_stop_and_indicators_stay_light(self):
        self.assertEqual(self.ui.stop_btn["style"], "TButton")
        for name in ("TButton", "Alert.TLabel", "Horizontal.TProgressbar", "TEntry", "TCombobox"):
            for state in ((), ("active",), ("pressed",), ("disabled",), ("focus",)):
                for prop in ("background", "selectbackground"):
                    color=self.style.lookup(name,prop,state)
                    self.assertGreaterEqual(min(self.root.winfo_rgb(color)),180*257,(name,prop,state))
        for log in (self.ui.laser, self.ui.raman):
            self.assertEqual(log.box.tag_cget("error","background"),log.box["background"])
            self.assertEqual(log.box.tag_cget("error","foreground"),log.box["foreground"])
            self.assertGreaterEqual(min(self.root.winfo_rgb(log.box["selectbackground"])),180*257)

    def test_normal_text_and_neutral_logs(self):
        def check(parent):
            for widget in parent.winfo_children():
                for option in ("foreground", "background", "selectforeground", "selectbackground"):
                    if option in widget.keys():
                        self.gray(widget[option])
                if "font" in widget.keys() and widget["font"]:
                    self.regular(widget["font"])
                check(widget)
        with patch.object(self.ui, "show") as show:
            self.ui.setup()
            self.addCleanup(show.call_args.args[0].destroy)
            check(self.root)
        for log in (self.ui.laser, self.ui.raman):
            self.regular(log.box.tag_cget("stamp", "font"))
            for tag in ("stamp", "error"):
                for opt in ("foreground", "background"):
                    self.gray(log.box.tag_cget(tag, opt))

    def test_axis_dropdown_and_widest_approval_code(self):
        menu = self.root.tk.call("ttk::combobox::PopdownWindow", str(self.ui.axis))
        self.regular(self.root.tk.call(f"{menu}.f.l", "cget", "-font"))
        entry = next(w for w in self.ui.approval_row.winfo_children() if isinstance(w, ttk.Entry))
        self.regular(entry["font"])
        width = max(self.root.tk.call("font", "measure", entry["font"], "R-" + c * 10)
                    for c in "0123456789ABCDEF")
        self.assertGreaterEqual(entry.winfo_reqwidth(), width + 12)

    def test_toolbar_rows(self):
        for bar in (self.ui.bar, self.ui.tools):
            for group in bar.groups:
                self.assertLessEqual(group.winfo_reqheight(), 33)
