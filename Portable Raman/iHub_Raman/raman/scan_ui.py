"""Local review for fixed-height XY lines and grids."""
import tkinter as tk
from tkinter import ttk

from .appearance import BASE, LARGE
from .focus_light import FIRST_FRAME_WAIT_MS
from .linked_scan import build_manual_scan, build_scan, scan_shape
from .spectrometer import Power, validate_integration
from .spectrum_ui import profile_text
from .workflow import XY_CLIP_WARNING_LIMIT


def linked_dialog(app, operation, plane, transfer, completion, *, manual_axis=None):
    grid = operation == "grid_scan"
    manual = plane is None
    if manual_axis is not None and (not manual or transfer or
            manual_axis not in (("XY",) if grid else ("X", "Y"))):
        raise ValueError("Invalid local scan selection.")
    title = "Grid Scan" if grid else "Line Scan"
    if manual:
        title = "Manual Grid Scan" if grid else "Manual 1D Scan"
    win, panel = app.dialog(title)
    reviewing = False
    # Only a desktop launch has already run its own automatic USB check.
    checked = app.ctl.usb if manual_axis is not None else None

    def dismissed(event):
        if event.widget is win and not reviewing:
            completion.cancel()
    win.bind("<Destroy>", dismissed)
    if manual:
        heading = ttk.Label(panel, font=LARGE)
        heading.pack(anchor="w")
        sample = "Hold current Z · XY only"
    else:
        ttk.Label(panel, text=f"Focus Z {plane.confirmed_z_mm:.5f} mm   ·   XY only", font=LARGE).pack(anchor="w")
        sample = "Same silicon plane" if plane.calibration_id else "Same focal plane"
    ttk.Label(panel, text=f"{sample}   ·   {profile_text(app.ctl)}").pack(anchor="w", pady=(2, 8))
    naming = ttk.Frame(panel)
    naming.pack(fill="x", pady=(0, 6))
    scan_name = tk.StringVar(win)
    ttk.Label(naming, text="Scan name").pack(side="left")
    ttk.Entry(naming, name="scan_name", textvariable=scan_name, font=BASE,
              width=24).pack(side="left", fill="x", expand=True, padx=6)
    settings = ttk.Frame(panel)
    settings.pack(anchor="w")
    presets = {p.label: p for p in Power}
    power = tk.StringVar(win, value=Power.LOW.label)
    values = {"integration_ms": tk.StringVar(win, value="100"), "scan_name": scan_name}
    ttk.Label(settings, text="Power").pack(side="left")
    ttk.Combobox(settings, name="power", textvariable=power, state="readonly",
                 values=tuple(presets), width=9, font=BASE).pack(side="left", padx=(5, 12))
    ttk.Label(settings, text="Integration (ms/frame)").pack(side="left")
    ttk.Spinbox(settings, name="integration_ms", textvariable=values["integration_ms"],
                from_=100, to=10000, increment=1, width=7, font=BASE).pack(side="left", padx=(5, 12))
    shape = ttk.Frame(panel)
    shape.pack(anchor="w", pady=(4, 0))
    if grid:
        counts = (("nx", "X points"), ("ny", "Y points"))
    else:
        counts = (("points", "Points"),)
        values["axis"] = tk.StringVar(win, value=manual_axis or "Y")
        ttk.Label(shape, text="Line axis").pack(side="left")
        ttk.Combobox(shape, name="axis", textvariable=values["axis"], state="readonly",
                     values=("X", "Y"), width=3, font=BASE).pack(side="left", padx=(5, 12))
    for key, label in counts:
        values[key] = tk.StringVar(win, value="10")
        ttk.Label(shape, text=label).pack(side="left")
        ttk.Spinbox(shape, name=key, textvariable=values[key], from_=2 if grid else 1,
                    to=100, increment=1, width=5, font=BASE).pack(side="left", padx=(5, 12))
    ttk.Label(shape, text="2–100 per axis · 400 total max" if grid else "1–100 points").pack(side="left")
    exposure = ttk.Label(panel)
    exposure.pack(anchor="w", pady=(4, 8))
    box = ttk.LabelFrame(panel, text="Samples (mm)", padding=6)
    box.pack(fill="x")
    entries = {}
    for col, label in enumerate(("Start", "Step ±"), 1):
        box.columnconfigure(col, weight=1)
        ttk.Label(box, text=label).grid(row=0, column=col, sticky="w", padx=4)
    for row, axis in enumerate("XY", 1):
        ttk.Label(box, text=axis).grid(row=row, column=0, padx=4)
        for col, key in enumerate(("start_" + axis.lower(), "d" + axis.lower()), 1):
            values[key] = tk.StringVar(win, value=app.values.get(key, ""))
            entries[key] = ttk.Entry(box, name=key, width=10, textvariable=values[key], font=BASE)
            entries[key].grid(row=row, column=col, padx=4, pady=2, sticky="ew")
    direction = ttk.Label(panel, text="Blank start = current position   ·   X reverses on alternate rows")
    direction.pack(anchor="w", pady=(4, 0))
    fixed_step = tk.StringVar(win, value="—")
    note = ttk.Label(panel, wraplength=510, justify="left")
    note.pack(anchor="w", pady=8)
    actions = ttk.Frame(panel)
    actions.pack(fill="x", pady=(8, 0))

    def plan_now():
        with app.ctl.lock:
            if completion.done():
                raise ValueError("Campaign expired. Close this window.")
            if checked is None or checked is not app.ctl.usb:
                raise ValueError("Select Check USB to review the path.")
            fields = {key: var.get().strip() for key, var in values.items()
                      if key not in entries or not entries[key].instate(["disabled"])}
            # Blank bounds use build_scan's station defaults. Keep tighter site limits.
            for key in ("Xlo", "Xhi", "Ylo", "Yhi"):
                if app.values.get(key, "").strip():
                    fields[key] = app.values[key]
            fields["power"] = Power.require(presets.get(power.get())).name
            if manual:
                plan = build_manual_scan(operation, checked["axes"], fields)
            else:
                plan = build_scan(operation, plane, checked["axes"], fields)
            return plan, app.ctl.review_home(plan)

    def update(*_):
        preset = presets.get(power.get())
        if manual:
            heading.config(text="Current (mm)   " + "   ".join(
                f"{a} {checked['axes'][a]['mm']:.5f}" for a in "XYZ") if checked else "Check USB for current XYZ")
        moving = "XY" if grid else values["axis"].get()
        if not grid:
            fixed = "Y" if moving == "X" else "X"
            direction.config(text=f"Blank start = current position   ·   {fixed} fixed after approach")
            # Keep each axis's typed settings when switching directions.
            for axis in "XY":
                key = "d" + axis.lower()
                if entries[key].instate(["disabled"]) != (axis == fixed):
                    entries[key].configure(textvariable=fixed_step if axis == fixed else values[key],
                                           state="disabled" if axis == fixed else "normal")
        try:
            nx, ny = scan_shape(operation, moving, {k: values[k].get().strip() for k, _ in counts})
            total = nx * ny
            ms = validate_integration(values["integration_ms"].get())
            Power.require(preset)
            reuse = not manual and plane.matches_dark(preset.name, ms)
            dark = "Reuse Auto Focus dark" if reuse else "Capture one new dark"
            output = "Local + VT ARC" if transfer else "Local only"
            exposure.config(text=f"Continuous during XY moves   ·   {preset.value[1]} mW nominal   ·   "
                                 f"{total} {'point' if total == 1 else 'points'} × 1 frame\n"
                                 f"SDK ON → first frame ≥{FIRST_FRAME_WAIT_MS} ms   ·   {dark}   ·   {output}\n"
                                 f"Saturation warning above {XY_CLIP_WARNING_LIMIT} pixels per frame. Scanning continues.",
                            style="TLabel")
        except ValueError as exc:
            exposure.config(text=str(exc), style="Alert.TLabel")
            note.config(text="")
            review_btn.state(["disabled"])
            return
        try:
            plan, _ = plan_now()
            xs, ys = zip(*plan.grid())
            paths = [f"{axis}   {plan.origin[axis]:.5f} → {points[0]:.5f} → {points[-1]:.5f} mm"
                     f"   ·   Span {max(points)-min(points):g} mm"
                     for axis, points in (("X", xs), ("Y", ys))]
            note.config(text=f"Current → Start → Last sample   ·   {plan.light_timeout_s} s timeout\n"
                             + "\n".join(paths), style="TLabel")
            review_btn.state(["!disabled"])
        except (ValueError, RuntimeError) as exc:
            note.config(text=str(exc), style="Alert.TLabel")
            review_btn.state(["disabled"])

    def check():
        nonlocal checked
        checked = None
        review_btn.state(["disabled"])

        def ready():
            nonlocal checked
            checked = app.ctl.usb
            update()

        def finished():
            if app.pending_review is not None:
                win.after(120, finished)
                return
            usb_btn.state(["!disabled"])
            if checked is None:
                note.config(text="USB check did not pass. Check the controller log.")
        if app.before_operation(ready, owner=win) is not None:
            usb_btn.state(["disabled"])
            note.config(text="Checking USB and stationary axes...", style="TLabel")
            win.after(120, finished)

    def review():
        nonlocal reviewing
        try:
            plan, reviewed = plan_now()
        except (RuntimeError, ValueError) as exc:
            note.config(text=str(exc), style="Alert.TLabel")
            review_btn.state(["disabled"])
            return
        reviewing = True
        win.destroy()
        try:
            app.review_plan(plan, reviewed, linked=transfer, completion=completion)
        except Exception:
            completion.cancel()
            raise

    usb_btn = ttk.Button(actions, text="Check USB", command=lambda: app.safe(check))
    usb_btn.pack(side="left")
    review_btn = ttk.Button(actions, text="Review scan...", command=lambda: app.safe(review))
    review_btn.pack(side="right")
    ttk.Button(actions, text="Cancel", command=win.destroy).pack(side="right", padx=5)
    for var in (power, *values.values()):
        var.trace_add("write", update)
    update()
    app.show(win)
