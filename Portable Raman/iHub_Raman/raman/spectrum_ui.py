"""Local spectral review, independent of the scan and motion dialogs."""
from pathlib import Path
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from .analysis import fit_peak, read_viewer_csv
from .appearance import BASE
from .plot import peaks
from .spectrum_data import reference_proposal, current_reference
from .spectrometer import Power
from .workflow import ID


def profile_text(ctl):
    p = ctl.profile
    if ctl.profile_error:
        return "Nominal 785 nm · profile unavailable"
    if p is None:
        return "Nominal 785 nm · no correction"
    return (f"{p['excitation_nm']:.5f} nm  ·  {p['offset_cm_1']:+.3f} cm⁻¹"
            f"  ·  {p['method']}  ·  {p['utc'][:10]}")


def fit_dialog(app):
    plot = app.plot
    if not plot.frame or plot.frame.get("phase") == "dark":
        raise ValueError("Open or acquire a light spectrum first.")
    app.focus.set(False)
    if plot.focus_mode:
        plot.switch(False)
    frame = plot.frame
    lo, hi = plot.zoom or plot.extent
    if not plot.zoom:
        top = peaks(plot.values, plot.axis, (lo,hi))
        if top:
            center = plot.axis[top[0][0]]
            lo,hi = max(lo,center-25), min(hi,center+25)
    win,panel = app.dialog("Peak fitting")
    ttk.Label(panel,text=f"{plot.kind}   ·   {plot.signal}").pack(anchor="w")
    ttk.Label(panel,text="Select one peak and both shoulders (cm⁻¹).").pack(anchor="w",pady=(4,8))
    entry = ttk.Frame(panel)
    entry.pack(fill="x")
    method=ttk.Combobox(entry,state="readonly",values=("Lorentzian","Gaussian"),width=12,font=BASE)
    method.current(0)
    method.pack(side="left")
    bounds=[]
    for label,value in (("From",lo),("To",hi)):
        ttk.Label(entry,text=label).pack(side="left",padx=(10,4))
        field=ttk.Entry(entry,font=BASE,width=9)
        field.insert(0,f"{value:.3f}")
        field.pack(side="left")
        bounds.append(field)
    result=ttk.Label(panel,text="The fit will appear as a dashed line.",wraplength=440)
    result.pack(fill="x",pady=12)

    def estimate():
        try:
            if plot.frame is not frame:
                raise ValueError("The displayed spectrum changed. Open Peak Fit again.")
            a,b=(float(v.get()) for v in bounds)
            if a<plot.axis[0] or b>plot.axis[-1]:
                raise ValueError("Choose bounds inside the measured range.")
            maxima=frame.get("max_counts",frame["counts"])
            if any(v>=65535 for x,v in zip(plot.axis,maxima) if a<=x<=b):
                raise ValueError("The selected interval contains saturated data.")
            fit=fit_peak(plot.axis,plot.values,a,b,method.get())
            plot.markers=[]
            plot.fit=fit
            if a<plot.extent[0] or b>plot.extent[1]:
                app.full_range.set(True)
                plot.full_range=True
            plot.zoom=(a,b)
            plot.render()
            text=(f"{fit['method']}   ·   Center {fit['center']:.3f} cm⁻¹   ·   "
                  f"FWHM {fit['fwhm']:.3f} cm⁻¹\nHeight {fit['amplitude']:,.1f} counts"
                  f"   ·   R² {fit['r_squared']:.4f}")
            result.config(text=text)
            app.raman.append(text.replace("\n","   ·   "))
        except (ArithmeticError, ValueError) as exc:
            plot.fit=None
            plot.render()
            result.config(text=str(exc))
    actions=ttk.Frame(panel)
    actions.pack(fill="x")
    def clear():
        plot.fit=None
        plot.reset()
        result.config(text="Fit cleared.")
    ttk.Button(actions,text="Clear Fit",command=clear).pack(side="left")
    ttk.Button(actions,text="Close",command=win.destroy).pack(side="right")
    ttk.Button(actions,text="Fit Peak",command=estimate).pack(side="right",padx=6)
    app.show(win)


def calibration_dialog(app):
    ctl=app.ctl
    with ctl.lock:
        ctl._idle()
        current=ctl.reference_frame if ctl.frame is ctl.reference_frame and app.plot.frame is ctl.frame else None
    win,panel=app.dialog("Calibration Settings")
    ttk.Label(panel,text=f"{ID[0]}   ·   S/N {ID[1]}   ·   Single-crystal silicon 520.6 cm⁻¹").pack(anchor="w")
    ttk.Label(panel,text=profile_text(ctl),wraplength=515).pack(anchor="w",pady=(4,10))
    box=ttk.LabelFrame(panel,text="Wavenumber calibration",padding=10)
    box.pack(fill="x")
    ttk.Label(box,text="Use a focused silicon reference. No stage motion or autofocus.").pack(anchor="w")
    ttk.Label(box,text="One dark and one Low exposure, or a dark-subtracted Viewer CSV.").pack(anchor="w")
    ttk.Label(box,text="Calibration always uses dark-subtracted counts.").pack(anchor="w")
    buttons=ttk.Frame(box)
    buttons.pack(fill="x",pady=(9,7))
    use_fit=tk.BooleanVar(value=app.cal_fit)
    source_label=ttk.Label(box,wraplength=480)
    fit_check=ttk.Checkbutton(box,text="Use Lorentzian fitting",variable=use_fit)
    fit_check.pack(anchor="w")
    source_label.pack(anchor="w",pady=(8,4))
    result=ttk.Label(box,wraplength=480,justify="left")
    result.pack(anchor="w")
    actions=ttk.Frame(panel)
    actions.pack(fill="x",pady=(12,0))
    choice={}

    def preview():
        app.cal_fit=use_fit.get()
        apply_btn.state(["disabled"])
        choice.pop("proposal",None)
        frame=choice.get("frame")
        if not frame:
            source_label.config(text="No reference selected.")
            result.config(text="The current settings will stay in use.")
            return
        src=choice["source"]
        viewer="file" in src
        source_label.config(text=src["file"]+"   ·   "+src["date"] if viewer else "Station   ·   "+frame["utc"])
        try:
            p=reference_proposal(frame,app.cal_fit)
        except (ValueError, ArithmeticError) as exc:
            result.config(text=f"Not applied. {exc}")
            return
        info=(f"Measured {p['peak_cm_1']:.3f} cm⁻¹   ·   Target 520.600 cm⁻¹\n"
              f"New wavelength {p['excitation_nm']:.5f} nm   ·   "
              f"Total offset {p['offset_cm_1']:+.3f} cm⁻¹")
        if not current_reference(frame):
            info+="\nArchive preview only. Choose a reference measured today to apply."
        else:
            choice["proposal"]=p
            apply_btn.state(["!disabled"])
        result.config(text=info)

    def use_viewer(frame, filename):
        choice.update(frame=frame,source=dict(file=filename,date=frame["measured_at"],
                      origin="Viewer",source_nm=frame["source_nm"],frame_count=frame["frame_count"]))
        app.focus.set(False)
        app.plot.focus_mode=False
        app.plot.zoom=(460.,580.)
        app.show_frame(frame,f"Viewer · {frame['frame_count']} frame(s)",[])
        preview()

    def select_viewer():
        name=filedialog.askopenfilename(parent=win,title="Choose a dark-subtracted silicon reference",
                                        filetypes=[("RamanSpectrumViewer","*.csv")])
        if not name:
            return
        choice.clear()
        preview()
        try:
            frame=read_viewer_csv(name)
            use_viewer(frame,Path(name).name)
        except (OSError, ValueError, ArithmeticError) as exc:
            result.config(text=str(exc))

    def capture():
        try:
            preview()
            reviewed=ctl.reference_ready(Power.LOW)
            opened=time.monotonic()
            if not messagebox.askokcancel("Confirm one Low reference",
                    "One dark frame and one Low 5 mW nominal exposure at the current position. "
                    "No motion, upload or automatic repeat. The power selector is ignored.\n\n"
                    "Invisible 785 nm Class 3B laser. Emission can exceed 100 ms. "
                    "I am the trained operator on site. I have checked the silicon reference, "
                    "enclosed direct and reflected beams, interlocks, protective equipment "
                    "and independent emergency shutdown under the lab procedure. "
                    "I will verify shutdown at the instrument.\n\nCapture the reference now?",
                    default="cancel",icon="question",parent=win):
                return
            if time.monotonic()-opened>60 or app.root.state() not in ("normal","zoomed"):
                raise RuntimeError("Review expired or station window unavailable.")
            ctl.last_ui_tick=time.monotonic()
            app.await_reference=ctl.capture_reference(reviewed)["session_id"]
            win.destroy()
            app.stop_btn.focus_set()
        except (RuntimeError, ValueError) as exc:
            result.config(text=str(exc))

    def apply():
        p=choice.get("proposal")
        if p is None:
            return
        frame=choice["frame"]
        src=choice["source"]
        check=("The CSV does not identify the spectrometer. I verified the original file, "
               "its acquisition settings and its instrument serial on site." if "file" in src else
               "I verified safe shutdown after the reference exposure.")
        if not messagebox.askokcancel("Apply calibration",
                f"{check}\n\nI confirm a focused, unsaturated single-crystal silicon reference "
                f"from {ID[0]} S/N {ID[1]}.\n\n"
                f"Apply {p['excitation_nm']:.5f} nm to future spectra? "
                "Existing files and the autofocus search do not change.",
                default="cancel",parent=win):
            return
        try:
            ctl.set_calibration(p,src,frame)
            app.raman.append(profile_text(ctl))
            win.destroy()
        except (OSError, ValueError, RuntimeError) as exc:
            result.config(text=str(exc))

    def reset():
        if messagebox.askokcancel("Reset wavelength",
                f"Restore nominal 785 nm for {ID[1]}? Saved spectra stay unchanged.",
                default="cancel",parent=win):
            try:
                ctl.set_calibration()
                app.raman.append(profile_text(ctl))
                win.destroy()
            except (OSError, ValueError, RuntimeError) as exc:
                result.config(text=str(exc))

    def request_reference():
        if app.pending_review is None:
            result.config(text="Checking USB before reference capture. Close to cancel.")
            app.safe(lambda:app.before_operation(capture,owner=win))
    ttk.Button(buttons,text="Capture Reference...",command=request_reference).pack(side="left")
    ttk.Button(buttons,text="Viewer CSV...",command=select_viewer).pack(side="left",padx=7)
    fit_check.config(command=preview)
    ttk.Button(actions,text="Reset to 785 nm",command=reset).pack(side="left")
    ttk.Button(actions,text="Close",command=win.destroy).pack(side="right")
    apply_btn=ttk.Button(actions,text="Apply...",command=apply)
    apply_btn.pack(side="right",padx=7)
    if current:
        choice.update(frame=current,source=dict(origin="Station",session_id=current["session_id"],date=current["utc"]))
    if app.plot.frame and app.plot.frame.get("format")=="RamanSpectrumViewer":
        use_viewer(app.plot.frame,app.plot.frame["viewer_name"] or "Viewer export")
    else:
        preview()
    app.show(win)
