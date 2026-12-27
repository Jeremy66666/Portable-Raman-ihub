"""Windows desktop controller for the portable Raman station."""
import ctypes
import os
import queue
import sys
import threading
import time
import tkinter as tk
import webbrowser
from concurrent.futures import Future
from pathlib import Path
from typing import NamedTuple
from tkinter import filedialog, messagebox, ttk

from raman import appearance, ihub, spectrum_ui, transfer
from raman.spectrum_data import load_frame
from raman.appearance import BASE, INK, MUTED, PAPER
from raman.controller import Controller, MANUAL_LASER
from raman.focus_light import FIRST_FRAME_WAIT_MS, OFF_REVIEW
from raman.wheel import WheelReview, monitor_bounds
from raman.manual import prepare
from raman.motion import SERIALS, ACTUATOR_MODEL, COUNTS_PER_MM, active_limits, software_limits, home_snapshot
from raman.plot import Chart, peaks
from raman.spectrometer import Power, validate_integration
from raman.workflow import Plan
from raman.linked_scan import ScanPlan
from raman.scan_ui import linked_dialog
from raman.zero_focus import ZeroPlan
from raman.desktop import (PROJECT, STATION, SDK, ONLINE, RESTORE, STOPPING, STOP_REQUEST,
                           STOP_BLOCKED, STOP_COMPLETE, Signal, running, unique, usb_signals, LAUNCHER)

TITLE = "Laser + RamanAutofocus Controller"
CHECK_POWER = {power.label: power for power in Power}


class ManualApproval(NamedTuple):
    reviewed: tuple
    wheel: WheelReview
    ms: int
    worker: threading.Thread
    usb: dict


class Toolbar(ttk.Frame):
    """Wrap whole control groups together on narrower displays."""
    def __init__(self,parent):
        super().__init__(parent)
        self.groups=[]
        self.layout=None
        self.wrap_last=None
        self.bind("<Configure>",self.wrap)

    def group(self):
        group=ttk.Frame(self)
        self.groups.append(group)
        return group

    def wrap(self,event=None):
        span=max(640,self.winfo_width())
        widths=[g.winfo_reqwidth() for g in self.groups]
        if self.layout==(span,widths):
            return
        self.layout=(span,widths)
        row=used=0
        # On narrow screens keep Stop, Laser OFF and both acquisition buttons together.
        items=list(zip(self.groups,widths))
        if self.wrap_last and sum(widths)+9*(len(widths)-1)>span:
            items.sort(key=lambda pair: pair[0] is self.wrap_last)
        for group,width in items:
            if used and used+width>span:
                row+=1
                used=0
            group.place(x=used,y=row*33)
            used+=width+9
        self.configure(height=(row+1)*33)


class Log(ttk.Frame):
    def __init__(self,parent,title):
        super().__init__(parent)
        self.heading=ttk.Label(self,text=title,anchor="w")
        self.heading.pack(fill="x",pady=(0,4))
        panel=tk.Frame(self,highlightthickness=1,highlightbackground="#a9a9a9")
        panel.pack(fill="both",expand=True)
        self.box=tk.Text(panel,wrap="word",font=BASE,width=1,height=3,state="disabled",
                         bg=PAPER,fg=INK,bd=0,highlightthickness=0,padx=7,pady=5,spacing3=3)
        scroll=ttk.Scrollbar(panel,orient="vertical",command=self.box.yview)
        scroll.pack(side="right",fill="y")
        self.box.configure(yscrollcommand=scroll.set)
        self.box.pack(fill="both",expand=True)
        self.box.tag_configure("stamp",foreground=MUTED,font=appearance.SMALL)
        self.box.tag_configure("error",foreground=INK,background=PAPER)

    def append(self,text,level="",stamp=None):
        b=self.box
        tail=b.yview()[1]>.99
        b.config(state="normal")
        b.insert("end",(stamp or time.strftime("%H:%M:%S"))+"  ","stamp")
        if level:
            b.insert("end","["+level.upper()+"] ",level)
        b.insert("end",text+"\n")
        if int(b.index("end-1c").split(".")[0])>1500:
            b.delete("1.0","301.0")
        if tail:
            b.see("end")
        b.config(state="disabled")


def parse_plan(values,rows,axis=None):
    if set(rows)!=set("XYZ") or any(not r["homed"] for r in rows.values()):
        raise ValueError("Home and position all three stages under the lab procedure, then run Check USB.")
    try:
        bounds={a:[float(values[a+"lo"]),float(values[a+"hi"])] for a in "XYZ"}
        args={k:float(values[k]) for k in ("radius","clearance","dx","dy")}
        args.update(nx=int(values["nx"]),ny=int(values["ny"]))
    except (ValueError,KeyError):
        raise ValueError("Complete Scan Setup with numeric limits, step sizes, Z radius and Clearance Z.") from None
    if axis is not None:
        if axis not in ("X","Y"):
            raise ValueError("Select either X or Y for a line scan.")
        args["ny" if axis=="X" else "nx"]=1
    return Plan({a:r["mm"] for a,r in rows.items()},bounds,**args).validate()


def zero_plan(rows, maximum, step, first="0", *, power=Power.LOW, integration_ms=100):
    home_snapshot(rows, from_zero=True)
    try:
        end,spacing,begin=float(maximum),float(step),float(first)
    except (ValueError,TypeError):
        raise ValueError("Enter the first sample, safe Z stop and coarse step in mm.") from None
    return ZeroPlan(dict(X=rows["X"]["mm"], Y=rows["Y"]["mm"], Z=0.),
                    end,spacing,begin,power=Power.require(power).name,
                    integration_ms=validate_integration(integration_ms)).validate()


def travel_note(rows):
    """Advisories belong with the motion settings. Faults always stay visible."""
    blocked = software_limits(rows)
    flags = [a for a,r in rows.items() if r.get("status_bits",0)&0xC and a not in blocked]
    unset = [a for a,r in rows.items() if not r.get("controller_limits_set")]
    notes = []
    if flags:
        notes.append(f"Software flags ignored on {', '.join(flags)}.")
    if unset:
        notes.append(f"Travel limits unset on {', '.join(unset)}.")
    if notes:
        notes.append("Verify safe travel on site.")
    return " ".join(notes)


class StagePanel(ttk.Frame):
    """Keep homing in the first toolbar and expand manual controls on demand."""
    def __init__(self,parent,station):
        super().__init__(parent)
        self.station=station
        self.fields={}
        self.buttons={}
        self.positions={}
        self.last=None
        shortcuts=station.bar.group()
        station.bar.wrap_last=shortcuts
        ttk.Label(shortcuts,text="REAL MOTION").pack(side="left",padx=(0,7))
        for axis in SERIALS:
            # Only StagePanel.refresh owns Home button state. Generic toolbar
            # updates must never reactivate Home while a move is running.
            button=ttk.Button(shortcuts,text="Home "+axis,
                              command=lambda a=axis:station.safe(lambda:self.request(a,"home")))
            button.pack(side="left",padx=(0,3))
            button.state(["disabled"])
            self.buttons[axis,"home"]=button
        self.all_home=ttk.Button(shortcuts,text="Home XYZ",state="disabled",
                                command=lambda:station.safe(lambda:self.request("XYZ","home")))
        self.all_home.pack(side="left",padx=(0,3))
        self.toggle_btn=station.button(shortcuts,"Manual Move ▾",self.toggle,False)
        self.usb_btn=station.button(shortcuts,"Check USB",station.check_usb)

        ttk.Separator(self).pack(fill="x",pady=(0,3))
        title=ttk.Frame(self)
        title.pack(fill="x")
        ttk.Label(title,text="Manual Move").pack(side="left",padx=(0,12))
        self.hint=ttk.Label(title,width=1)
        self.hint.pack(side="left",fill="x",expand=True)
        grid=ttk.Frame(self)
        grid.pack(fill="x",pady=(2,0))
        headings=("KDC101","Status","Counts","Position (mm)","−","Step (mm)","+",
                  "Target (mm)","Absolute","Min (mm)","Max (mm)")
        for i,label in enumerate(headings):
            grid.columnconfigure(i,weight=1 if i not in (4,6) else 0)
            ttk.Label(grid,text=label,anchor="center").grid(row=0,column=i,sticky="ew")
        for j,(axis,serial) in enumerate(SERIALS.items(),1):
            ttk.Label(grid,text=f"{axis}  {serial}").grid(row=j,column=0,padx=4)
            labels=[]
            for i,width in enumerate((12,10,10),1):
                label=ttk.Label(grid,width=width,anchor="center")
                label.grid(row=j,column=i,sticky="ew")
                labels.append(label)
            self.positions[axis]=labels
            for col,action,caption in ((4,"-","−"+axis),(6,"+","+"+axis),(8,"move","Move "+axis)):
                b=ttk.Button(grid,text=caption,state="disabled",
                    command=lambda a=axis,k=action:station.safe(lambda:self.request(a,k)))
                b.grid(row=j,column=col,padx=3,pady=1,sticky="ew")
                self.buttons[axis,action]=b
            for col,key in ((5,"step"),(7,"target"),(9,"lo"),(10,"hi")):
                var=tk.StringVar(value="0.01" if key=="step" else station.values.get(axis+key,""))
                box=ttk.Entry(grid,width=8,textvariable=var,justify="center")
                box.grid(row=j,column=col,padx=3,sticky="ew")
                self.fields[axis,key]=(var,box)
                if key in ("lo","hi"):
                    var.trace_add("write",lambda *args,k=axis+key,v=var:station.values.update({k:v.get().strip()}))

    def toggle(self):
        if self.station.ctl.snapshot()["state"] in MANUAL_LASER:
            return
        if self.winfo_manager():
            self.pack_forget()
            self.toggle_btn.config(text="Manual Move ▾")
        else:
            self.pack(after=self.station.tools,fill="x",pady=(0,5))
            self.toggle_btn.config(text="Manual Move ▴")

    def sync_limits(self):
        for axis in SERIALS:
            for key in ("lo","hi"):
                self.fields[axis,key][0].set(self.station.values[axis+key])

    def request(self,axis,action):
        self.station.before_operation(lambda:self.review(axis,action))

    def review(self,axis,action):
        ctl=self.station.ctl
        with ctl.lock:
            if ctl.active or ctl.approval or ctl.closing or ctl.laser_fault:
                return
            if not ctl.usb.get("usb_ok") or not ctl.last_probe or time.monotonic()-ctl.last_probe>300:
                raise RuntimeError("Run Check USB first. Readings expire after five minutes.")
            rows=ctl.usb["axes"]
        if axis=="XYZ":
            command=prepare(axis,action,rows)
        else:
            values=[self.fields[axis,key][0].get() for key in ("step","target","lo","hi")]
            command=prepare(axis,action,rows,*values)
        if action=="home":
            title=f"Path clear · Home {axis}"
        else:
            title=f"Path clear · Move {axis} to {command.target_mm:.5f} mm"
        self.station.footer_action(title,command.confirmation(),lambda:ctl.manual(command))

    def refresh(self,rows,fresh,busy,state,active):
        key=(rows,fresh,busy,state,active)
        if self.last and self.last[0] is rows and self.last[1:]==key[1:]:
            return
        self.last=key
        limits=active_limits(rows)
        soft=software_limits(rows)
        if active:
            hint=f"{state.title()} {active}  ·  Use Stop to request cancellation. Check the actual stage."
        elif busy:
            hint="Stage controls locked while a task or scan approval is active."
        elif limits:
            hint="Hardware limit active. Check the stage on site and refresh USB before proceeding."
        elif not fresh:
            hint="Positions refresh automatically before review."
        elif soft:
            hint="Check controller limit flags and stage settings on site."
        else:
            hint=f"Verify {ACTUATOR_MODEL} at {COUNTS_PER_MM:,} counts/mm. Set Min and Max before moving."
        self.hint.config(text=hint)
        for _,box in self.fields.values():
            box.state(["disabled" if busy else "!disabled"])
        problems=[]
        for axis,labels in self.positions.items():
            row=rows.get(axis) if fresh or active else None
            if not row:
                status="Awaiting check"
            elif active in (axis,"XYZ"):
                status=state.title()
            elif row["moving"]:
                status="Moving"
                problems.append(axis)
            elif axis in limits:
                status="Limit active"
            elif row.get("faults") or not row["enabled"]:
                status="Check axis"
                problems.append(axis)
            elif not row["homed"]:
                status="Not homed"
            elif axis in soft:
                status="Check limits"
            else:
                status="Homed"
            labels[0].config(text=status)
            labels[1].config(text=f"{row['counts']:,}" if row else "—")
            labels[2].config(text=f"{row['mm']:.5f}" if row and row["homed"] and
                             not (active in (axis,"XYZ") and state=="HOMING") else "—")
            for action in ("home","-","+","move"):
                # A stale reading can start a USB check, never a motor command.
                allow=not limits and not busy and (not fresh or (
                    row and status in ("Homed","Not homed","Check limits") and
                    (action=="home" or (row["homed"] and axis not in soft))))
                self.buttons[axis,action].state(["!disabled" if allow else "disabled"])
        can_home_all=not busy and not limits and not soft and not problems and (not fresh or set(rows)==set(SERIALS))
        self.all_home.state(["!disabled" if can_home_all else "disabled"])


class Station:
    def __init__(self,root,ctl,*,background=False):
        self.root,self.ctl=root,ctl
        self.background=background
        self.window_requests=queue.Queue(maxsize=1)
        self.focus_dialog=None
        self.transfer_dialog=None
        self.shutdown=threading.Event()
        self.external_shutdown=False
        self.startup_worker=None
        self.network="Connecting"
        self.last_network=None
        self.last_usb=None
        self.last_frame=None
        self.follow_plot=True
        self.pending_review=None
        self.review_panel=None
        self.laser_deadline=None
        self.laser_ready=None
        self.wheel_limits=None
        # Only the UI thread touches Tk. The USB worker can check the HWND directly.
        user32=ctypes.windll.user32
        client=root.winfo_id()
        def foreground():
            hwnd=user32.GetAncestor(client,2)  # GA_ROOT
            return bool(hwnd) and user32.GetForegroundWindow()==hwnd
        self.foreground=foreground
        self.cal_fit=True
        self.await_reference=None
        self.calibration_waiter=None
        self.subtract_dark=tk.BooleanVar(value=True)
        self.full_range=tk.BooleanVar(value=False)
        self.focus=tk.BooleanVar(value=False)
        self.idle_controls=[]
        self.aux_controls=[]
        self.values={a+side:"" for a in "XYZ" for side in ("lo","hi")}
        self.values.update(nx="1",ny="1",dx="0.05",dy="0.05",radius="0.08",clearance="")
        root.title(TITLE)
        sw,sh=root.winfo_screenwidth(),root.winfo_screenheight()
        width,height=min(1920,sw-44),min(890,sh-96)
        root.geometry(f"{width}x{height}+{max(0,(sw-width)//2)}+{max(0,(sh-height)//3)}")
        root.minsize(900,590)
        root.protocol("WM_DELETE_WINDOW",self.quit)
        def cancel_emission(reason):
            self.clear_review()
            if ctl.snapshot()["state"] == "CALIBRATING":
                ctl.stop()
            else:
                ctl.laser_off(reason)
        root.bind("<Escape>",lambda event:cancel_emission("Escape key"))
        root.bind("<Unmap>",lambda event:cancel_emission("Window hidden") if event.widget is root else None,add="+")
        appearance.configure(root)
        body=ttk.Frame(root,padding=(10,9,10,5))
        body.pack(fill="both",expand=True)
        self.bar=Toolbar(body)
        self.bar.pack(fill="x")
        self.stages=StagePanel(body,self)
        g=self.bar.group()
        self.stop_btn=self.button(g,"Stop",self.stop_all,False)
        g=self.bar.group()
        ttk.Label(g,text="Power").pack(side="left",padx=(0,5))
        self.power=ttk.Combobox(g,state="readonly",values=tuple(CHECK_POWER),width=8,font=BASE)
        self.power_pending_reset=False
        self.reset_power()
        self.power.bind("<<ComboboxSelected>>",self.power_changed)
        self.power.pack(side="left",padx=(0,5))
        self.integration=tk.StringVar(value="100")
        ttk.Label(g,text="Integration").pack(side="left",padx=(4,4))
        self.integration_box=ttk.Spinbox(g,from_=100,to=10000,increment=1,width=6,
                                        textvariable=self.integration,justify="right",font=BASE)
        self.integration_box.pack(side="left")
        ttk.Label(g,text="ms").pack(side="left",padx=(3,8))
        g=self.bar.group()
        self.arm_laser_btn=ttk.Button(g,text="Arm Laser",takefocus=False,state="disabled",
                                      command=lambda:self.safe(self.prepare_laser))
        self.arm_laser_btn.pack(side="left",padx=(0,3))
        self.ld_btn=ttk.Button(g,text="Laser ON",takefocus=False,state="disabled",
                               command=lambda:self.safe(self.laser_on))
        self.ld_btn.pack(side="left",padx=(0,3))
        self.off_btn=self.button(g,"Laser OFF",self.end_manual,False)
        self.off_btn.configure(width=9)
        g=self.bar.group()
        self.monitor_btn=ttk.Button(g,text="Monitor",width=13,takefocus=False,
                                    command=lambda:self.safe(lambda:self.ctl.detector_request(single=False)))
        root.bind("<FocusOut>",self.laser_focus_out,add="+")
        self.single_btn=ttk.Button(g,text="Single Scan",
                                   command=lambda:self.safe(lambda:self.ctl.detector_request(single=True)))
        for btn in (self.monitor_btn,self.single_btn):
            btn.pack(side="left",padx=(0,3))
            btn.state(["disabled"])
        self.tools=Toolbar(body)
        self.tools.pack(fill="x",pady=(2,3))
        g=self.tools.group()
        self.zero_btn=ttk.Button(g,text="Auto Focus",command=lambda:self.safe(lambda:self.before_operation(self.zero_dialog)))
        self.zero_btn.pack(side="left",padx=(0,3))
        self.scan_btn=self.button(g,"Grid Scan",lambda:self.launch(None))
        g=self.tools.group()
        self.axis=ttk.Combobox(g,state="readonly",values=("Y axis","X axis"),width=7,font=BASE)
        self.axis.current(0)
        self.axis.pack(side="left",padx=(0,4))
        self.line_btn=self.button(g,"1D Scan",lambda:self.launch(self.axis.get()[0]))
        g=self.tools.group()
        self.button(g,"Scan Setup...",self.setup)
        g=self.tools.group()
        self.follow_btn=self.button(g,"Auto Plot: ON",self.toggle_plot,False)
        self.button(g,"Redraw",self.draw_once,False)
        self.button(g,"Analyze Latest",self.analyze,False)
        self.button(g,"Peak Fit...",lambda:spectrum_ui.fit_dialog(self))
        g=self.tools.group()
        self.dark_box=ttk.Checkbutton(g,text="Dark Subtraction",variable=self.subtract_dark,
                                      command=self.change_display)
        self.dark_box.pack(side="left",padx=(0,6))
        self.dark_box.state(["disabled"])
        self.subtract_dark.set(False)
        ttk.Checkbutton(g,text="Full range",variable=self.full_range,
                        command=self.change_display).pack(side="left")
        g=self.tools.group()
        self.button(g,"Open iHub",self.open_ihub,False)
        g=self.tools.group()
        self.dark_btn=self.button(g,"Capture Dark",lambda:self.before_operation(self.capture_dark))
        self.button(g,"Calibration...",lambda:spectrum_ui.calibration_dialog(self))
        self.button(g,"Wheel Limits...",lambda:self.before_operation(self.edit_wheel_limits,manual=True))
        g=self.tools.group()
        self.button(g,"Check Globus",ctl.login)
        self.button(g,"Globus Transfer",self.show_transfer)
        self.button(g,"Open Data",self.open_data,False)
        self.button(self.tools.group(),"Open Spectrum...",self.open_spectrum)
        self.focus_box=ttk.Checkbutton(self.tools.group(),text="Focus curve",variable=self.focus,
                                       command=lambda:self.plot.switch(self.focus.get()))
        self.focus_box.pack(side="left",pady=5)
        ttk.Separator(body).pack(fill="x",pady=(0,6))
        footer=self.footer=ttk.Frame(body)
        footer.pack(side="bottom",fill="x",pady=(5,0))
        # Reserve the normal button height so a pending action never moves the plot.
        ttk.Frame(footer,width=1,height=self.stop_btn.winfo_reqheight()).pack(side="left")
        self.status=ttk.Label(footer)
        self.status.pack(side="left")
        self.hub=ttk.Label(footer)
        self.hub.pack(side="right",padx=5)
        self.progress=ttk.Progressbar(footer,length=112,mode="determinate")
        self.progress.pack(side="right",padx=8)
        self.counter=ttk.Label(footer)
        self.counter.pack(side="right")
        self.pause_btn=ttk.Button(footer,text="Pause",command=lambda:self.safe(ctl.pause))
        self.resume_btn=ttk.Button(footer,text="Path clear · Resume",command=lambda:self.safe(ctl.resume))
        self.message=ttk.Label(footer,anchor="w",width=1)
        self.message.pack(fill="x",expand=True,side="left",padx=2)
        self.main=ttk.Frame(body)
        self.main.pack(fill="both",expand=True)
        self.main.columnconfigure(0,weight=1)
        self.main.rowconfigure(0,weight=1)
        framed=tk.Frame(self.main,bg="white",highlightthickness=1,highlightbackground="#aaaaaa")
        framed.grid(row=0,column=0,sticky="nsew",padx=(0,10))
        self.plot=Chart(framed)
        self.plot.pack(fill="both",expand=True)
        self.side=ttk.Frame(self.main,width=360)
        self.side.grid(row=0,column=1,sticky="nsew")
        self.side.grid_propagate(False)
        self.side.columnconfigure(0,weight=1)
        self.side.rowconfigure(0,weight=1,uniform="logs")
        self.side.rowconfigure(1,weight=1,uniform="logs")
        self.laser=Log(self.side,"Laser Control")
        self.laser.grid(row=0,column=0,sticky="nsew",pady=(0,6))
        self.raman=Log(self.side,"RamanAutofocus / Analysis")
        self.raman.grid(row=1,column=0,sticky="nsew",pady=(6,0))
        self.main.bind("<Configure>",lambda e:self.side.configure(width=max(275,min(360,int(e.width*.29)))))
        self.laser.append("Arm Laser confirms on-site SOP and wheel limits. Only Laser ON starts manual emission.")
        self.laser.append("Laser OFF or Esc requests shutdown. Verify at the instrument.")
        self.raman.append("Auto Focus · Set power, integration and Z range in the Auto Focus window.")
        self.raman.append(spectrum_ui.profile_text(self.ctl))
        self.raman.append("Globus destination  "+transfer.DESTINATION)
        self.next_refresh = 0.
        self.poll_window()

    def button(self,group,title,fn,idle=True,style="TButton"):
        b=ttk.Button(group,text=title,style=style,command=lambda:self.safe(fn))
        b.pack(side="left",padx=(0,3))
        if idle:
            self.idle_controls.append(b)
        else:
            self.aux_controls.append(b)
        return b

    def safe(self,fn):
        try:
            fn()
        except Exception as exc:
            if (self.ctl.snapshot()["state"] in MANUAL_LASER or self.ctl.focus_light is not None
                    or self.ctl.linked_scan is not None):
                self.ctl.laser_off("UI exception")
                self.laser.append(f"OFF requested. Verify hardware shutdown. {exc}","error")
                return
            self.raman.append(str(exc),"error")
            if self.review_panel is not None or self.laser_deadline is not None:
                self.clear_review()

    def dialog(self,title):
        win=tk.Toplevel(self.root)
        win.withdraw()
        win.title(title)
        win.transient(self.root)
        win.resizable(False,False)
        win.bind("<Escape>",lambda e:win.destroy())
        panel=ttk.Frame(win,padding=14)
        panel.pack(fill="both",expand=True)
        return win,panel

    def show(self,win):
        win.update_idletasks()
        x=self.root.winfo_rootx()+(self.root.winfo_width()-win.winfo_reqwidth())//2
        y=self.root.winfo_rooty()+(self.root.winfo_height()-win.winfo_reqheight())//2
        win.geometry(f"+{max(0,x)}+{max(0,y)}")
        win.deiconify()
        win.grab_set()
        win.focus_set()

    def setup(self):
        win,panel=self.dialog("Scan Setup")
        values={k:tk.StringVar(value=v) for k,v in self.values.items()}
        group=ttk.LabelFrame(panel,text="Stage positions and safe travel (absolute mm)",padding=10)
        group.pack(fill="x")
        for i,head in enumerate(("Axis","KDC101","Last check","Minimum","Maximum")):
            ttk.Label(group,text=head).grid(row=0,column=i,sticky="w",padx=7,pady=3)
        rows=self.ctl.usb.get("axes",{}) if self.ctl.last_probe and time.monotonic()-self.ctl.last_probe<=300 else {}
        for j,(a,sn) in enumerate(SERIALS.items(),1):
            row=rows.get(a)
            pos=("Not homed" if not row["homed"] else f"{row['mm']:.5f}") if row else "Unavailable"
            for i,item in enumerate((a,sn,pos)):
                ttk.Label(group,text=item).grid(
                    row=j,column=i,sticky="w",padx=7,pady=5)
            for col,k in enumerate(("lo","hi"),3):
                ttk.Entry(group,width=11,textvariable=values[a+k]).grid(row=j,column=col,padx=7,pady=4)
        ttk.Label(group,text=f"Verify {ACTUATOR_MODEL} travel at {COUNTS_PER_MM:,} counts/mm and all clearances on site.").grid(columnspan=5,sticky="w",padx=7,pady=(6,1))
        note=travel_note(rows)
        if note:
            ttk.Label(group,text=note,wraplength=445).grid(columnspan=5,sticky="w",padx=7,pady=2)
        group=ttk.LabelFrame(panel,text="Scan grid and Z autofocus",padding=10)
        group.pack(fill="x",pady=9)
        for i,(name,key) in enumerate([("X points","nx"),("Y points","ny"),("DX (mm)","dx"),("DY (mm)","dy"),
                                      ("Z radius (mm)","radius"),("Clearance Z (mm)","clearance")]):
            j=2*(i%2)
            ttk.Label(group,text=name,width=17).grid(row=i//2,column=j,sticky="w",padx=7)
            ttk.Entry(group,width=11,textvariable=values[key]).grid(row=i//2,column=j+1,padx=7,pady=5)
        ttk.Label(group,text="Home Z once before scanning. The safe Z range must include zero.\n"
                  "The current position is the first XY point and Z search center.\n"
                  "Set 1 × 1 for Z only. The stage returns to Clearance Z after each point.\n"
                  "Each point uses 5 coarse frames, 5 fine frames and 1 repeat.").grid(
                  row=3,columnspan=4,padx=7,pady=(7,2),sticky="w")
        def apply(*, refocus=None):
            config={k:v.get().strip() for k,v in values.items()}
            try:
                for k,v in config.items():
                    if not v and k not in ("nx","ny","dx","dy","radius"):
                        continue
                    if k in ("nx","ny"):
                        if not 1<=int(v)<=100:
                            raise ValueError()
                    elif not (-1e6 < float(v) < 1e6):
                        raise ValueError()
                if not .016<=float(config["radius"])<=1:
                    raise ValueError()
            except ValueError:
                note_label.config(text="Check numbers, point counts (1–100) and Z radius (0.016–1 mm).")
                return
            self.values=config
            self.stages.sync_limits()
            self.raman.append(f"Grid {config['nx']} × {config['ny']} · Z autofocus ±{config['radius']} mm.")
            win.destroy()
            if refocus:
                axis=self.axis.get()[0] if refocus=="line" else None
                self.safe(lambda:self.before_operation(lambda:self.review_scan(axis)))
        advanced=ttk.Frame(panel)
        advanced.pack(fill="x",pady=4)
        ttk.Button(advanced,text="Review 1D + per-point AF...",command=lambda:apply(refocus="line")).pack(side="left")
        ttk.Button(advanced,text="Review Grid + per-point AF...",command=lambda:apply(refocus="grid")).pack(side="left",padx=6)
        ttk.Button(panel,text="Cancel",command=win.destroy).pack(side="right")
        ttk.Button(panel,text="Apply",command=apply).pack(side="right",padx=6)
        note_label=ttk.Label(panel,text="Apply saves settings only. No motion.",wraplength=340)
        note_label.pack(side="left")
        self.show(win)

    def reset_power(self):
        self.selected_power=Power.LOW.label
        self.power.set(self.selected_power)
        if hasattr(self,"dark_btn"):
            self.dark_btn.config(text="Capture Dark")
            self.tools.after_idle(self.tools.wrap)

    def power_changed(self,event):
        selected=self.power.get()
        if selected==self.selected_power:
            return
        self.selected_power=selected
        # Only a user selection shows a reminder. No hardware call or spectrum change.
        self.dark_btn.config(text="Power changed · Capture Dark")
        self.tools.after_idle(self.tools.wrap)

    def clear_review(self):
        self.pending_review=None
        panel,self.review_panel=self.review_panel,None
        if panel is not None:
            panel.destroy()
        self.laser_deadline=None
        self.laser_ready=None
        self.ld_btn.state(["disabled"])

    def footer_action(self,caption,detail,run,*,completion=None):
        """One local decision in the status bar. A check or timeout can never start hardware."""
        if self.review_panel is not None or self.pending_review is not None or self.laser_deadline is not None:
            if completion is not None:
                completion.cancel()
            return
        ctl=self.ctl
        with ctl.lock:
            ctl._idle()
            if ctl.state["state"]!="IDLE" or ctl.manual_marker.exists():
                if completion is not None:
                    completion.cancel()
                return
            worker,probe,usb=ctl.thread,ctl.last_probe,ctl.usb
        expires=time.monotonic()+60
        panel=ttk.Frame(self.footer)
        self.review_panel=panel
        if completion is not None:
            # Cancel, expiry, Esc and window close all destroy this panel.
            panel.bind("<Destroy>",lambda e:completion.cancel() if e.widget is panel else None)
        label=ttk.Label(panel,text=detail,anchor="w",width=1)
        def commit():
            if self.review_panel is not panel:
                return
            with ctl.lock:
                valid=(not ctl.active and not ctl.closing and not ctl.approval and not ctl.laser_fault
                       and not ctl.cancel.is_set() and not ctl.manual_marker.exists()
                       and ctl.thread is worker and ctl.state["state"]=="IDLE" and ctl.usb is usb
                       and probe and ctl.last_probe==probe and time.monotonic()-probe<=300
                       and usb.get("usb_ok") and usb["sensor"].get("laser_enabled") is False)
            if (not valid or time.monotonic()>=expires or self.root.grab_current()
                    or self.root.state() not in ("normal","zoomed") or self.root.focus_displayof() is None):
                self.clear_review()
                return
            if completion is not None and not completion.set_running_or_notify_cancel():
                self.clear_review()
                return
            self.clear_review()
            self.safe(run)
        confirm=ttk.Button(panel,text=caption,command=lambda:self.safe(commit))
        confirm.pack(side="right",padx=(4,0))
        cancel=ttk.Button(panel,text="Cancel",command=self.clear_review)
        cancel.pack(side="right",padx=4)
        label.pack(side="left",fill="x",expand=True)
        panel.place(x=0,y=0,relwidth=1,relheight=1)
        panel.lift()
        cancel.focus_set()
        self.root.after(60000,lambda:self.clear_review() if self.review_panel is panel else None)

    def end_manual(self):
        if (self.ctl.snapshot()["state"] in MANUAL_LASER or self.ctl.focus_light is not None
                or self.ctl.linked_scan is not None):
            self.ctl.laser_off()
            self.clear_review()
        elif self.laser_deadline is not None:
            self.cancel_laser_setup("Laser OFF selected.")

    def stop_all(self):
        self.clear_review()
        self.ctl.stop()

    def zero_dialog(self, *, from_ihub=False, focus_id="", calibration_id="", completion=None):
        win,panel=self.dialog("Auto Focus")
        self.focus_dialog=win
        reviewing=False
        if completion is not None:
            def dismissed(event):
                if event.widget is win and not reviewing:
                    completion.cancel()
            win.bind("<Destroy>",dismissed)
        # A Campaign can display this form but cannot request a USB check or use an old reading.
        checked=None if from_ihub else self.ctl.usb
        ttk.Label(panel,text="Fixed X and Y   ·   Home Z   ·   Dark reference   ·   Z search",
                  font=appearance.LARGE).pack(anchor="w",pady=(0,8))
        output=ttk.Label(panel)
        output.pack(anchor="w",pady=(0,6))
        if from_ihub:
            text=spectrum_ui.profile_text(self.ctl)
            if calibration_id:
                text+="\nSwitch to your sample if needed. Check the full Z Home path before sample Auto Focus."
            ttk.Label(panel,text=text,wraplength=490).pack(anchor="w",pady=(0,6))
        box=ttk.LabelFrame(panel,text="Auto Focus settings",padding=10)
        box.pack(fill="x")
        # Never inherit manual High or a previous run's illuminated travel.
        power=tk.StringVar(win,value=Power.LOW.label)
        integration=tk.StringVar(win,value="100")
        ttk.Label(box,text="Power").grid(row=0,column=0,sticky="w",padx=5,pady=3)
        ttk.Combobox(box,textvariable=power,values=tuple(CHECK_POWER),state="readonly",
                     width=10,font=BASE).grid(row=0,column=1,padx=6,sticky="ew")
        nominal=ttk.Label(box)
        nominal.grid(row=0,column=2,sticky="w")
        ttk.Label(box,text="Integration (ms)").grid(row=1,column=0,sticky="w",padx=5,pady=3)
        ttk.Spinbox(box,textvariable=integration,from_=100,to=10000,increment=1,width=10,
                    font=BASE).grid(row=1,column=1,padx=6,pady=2,sticky="ew")
        ttk.Label(box,text="100–10000 ms per frame").grid(row=1,column=2,sticky="w")
        ttk.Separator(box).grid(row=2,column=0,columnspan=3,sticky="ew",pady=7)
        limit=tk.StringVar(value="")
        first=tk.StringVar(value="0.1")
        step=tk.StringVar(value="0.04")
        for i,(label,var) in enumerate((("First sample (mm)",first),("Safe Z stop (mm)",limit),("Coarse step (mm)",step)),3):
            ttk.Label(box,text=label).grid(row=i,column=0,sticky="w",padx=5,pady=3)
            ttk.Entry(box,width=11,textvariable=var,font=BASE).grid(row=i,column=1,padx=6,pady=1,sticky="ew")
        ttk.Label(box,text="Use 0 to sample at home.").grid(row=3,column=2,sticky="w")
        ttk.Label(box,text="After Home. Leave clearance.").grid(row=4,column=2,sticky="w")
        ttk.Label(box,text="0.02 to 0.10 mm").grid(row=5,column=2,sticky="w")
        note=ttk.Label(box,text="",wraplength=472,justify="left")
        note.grid(row=6,column=0,columnspan=3,pady=(8,2),sticky="w")
        ttk.Label(panel,text="Continuous 785 nm · Class 3B. The laser stays on during Z moves and the repeat. "
                  "Integration sets detector time only. Verify the dose, travel, enclosure, interlocks and independent "
                  "shutdown on site. Stay at the controls. Laser OFF or Esc stops the run.",
                  wraplength=492,justify="left").pack(anchor="w",pady=(9,4))
        advisory=ttk.Label(panel,wraplength=492,justify="left")
        advisory.pack(anchor="w",pady=(0,5))
        def plan_now():
            if completion is not None and completion.cancelled():
                raise ValueError("Campaign expired. Cancel and run it again.")
            preset=Power.require(CHECK_POWER.get(power.get()))
            ms=validate_integration(integration.get())
            with self.ctl.lock:
                self.ctl._idle()
                if calibration_id and self.ctl.calibration_id!=calibration_id:
                    raise ValueError("Calibration changed. Restart the Campaign.")
                if checked is None or checked is not self.ctl.usb:
                    raise ValueError("Select Check USB here to verify the instrument before review.")
                if (not self.ctl.usb.get("usb_ok") or not self.ctl.last_probe or
                        time.monotonic()-self.ctl.last_probe>300):
                    raise ValueError("Readings expired. Check USB again before review.")
                rows=self.ctl.usb["axes"]
                missing=[a for a in "XY" if not rows[a]["homed"]]
                if missing:
                    raise ValueError("Not homed: "+", ".join(missing)+". Auto Focus only moves Z.")
                plan=zero_plan(rows,limit.get(),step.get(),first.get(),power=preset,integration_ms=ms)
                return plan,self.ctl.review_home(plan)
        def review():
            nonlocal reviewing
            try:
                plan,reviewed=plan_now()
                reviewing=True
                win.destroy()
                self.review_plan(plan,reviewed,linked=bool(focus_id),completion=completion)
            except (RuntimeError,ValueError) as exc:
                if win.winfo_exists():
                    note.config(text=str(exc))
                else:
                    if completion is not None:
                        completion.cancel()
                    self.raman.append(str(exc),"error")
        actions=ttk.Frame(panel)
        actions.pack(fill="x",pady=(5,0))
        def check():
            nonlocal checked
            checked=None
            start.state(["disabled"])
            advisory.config(text="")
            def ready():
                nonlocal checked
                checked=self.ctl.usb
                update()
            def finished():
                if self.pending_review is not None:
                    win.after(120,finished)
                    return
                usb_btn.state(["!disabled"])
                if checked is None:
                    note.config(text="USB check did not pass. Check the controller log before continuing.")
            if self.before_operation(ready,owner=win) is not None:
                usb_btn.state(["disabled"])
                note.config(text="Checking USB and stationary axes...")
                win.after(120,finished)
        usb_btn=ttk.Button(actions,text="Check USB",command=lambda:self.safe(check))
        usb_btn.pack(side="left")
        start=ttk.Button(actions,text="Review live search...",command=review)
        start.pack(side="right")
        ttk.Button(actions,text="Cancel",command=win.destroy).pack(side="right",padx=5)
        def update(*_):
            output.config(text=("Save locally + VT ARC folder on success · "+transfer.DESTINATION
                                if focus_id else "Save locally only"))
            selected=CHECK_POWER.get(power.get())
            nominal.config(text=f"{selected.value[1]} mW nominal · Continuous" if selected else "")
            zrow=checked and checked.get("axes",{}).get("Z")
            advisory.config(text=travel_note({"Z":zrow}) if zrow else "")
            try:
                plan,reviewed=plan_now()
                z_count=reviewed["counts"]["Z"]
                note.config(text=f"Home Z from {z_count/COUNTS_PER_MM:.5f} mm ({z_count} counts) with laser OFF. "
                                 "Check the full Home path.\n"
                                 f"Z {plan.start:g} → {plan.last_target_mm:.5f} mm · {plan.settings_label}\n"
                                 f"SDK ON → first frame ≥{FIRST_FRAME_WAIT_MS} ms · {plan.light_timeout_s} s timeout\n"
                                 f"{plan.intervals+1} coarse + 11 fine + 1 repeat\n"
                                 "After SDK OFF, Z stays at the confirmed focus."
                                 + (f"\nFirst sample at Home. Fine moves start at ≥{plan.clearance:.6f} mm."
                                    if plan.start==0 else ""))
                enabled=True
            except (RuntimeError,ValueError) as exc:
                note.config(text=str(exc))
                enabled=False
            start.state(["!disabled" if enabled else "disabled"])
        for v in (limit,step,first,power,integration):
            v.trace_add("write",update)
        update()
        self.show(win)

    def open_ihub(self):
        # Open the web project without refreshing services during an operation.
        # Never refresh hardware or subscriptions under a running task.
        with self.ctl.lock:
            monitor = self.ctl.active or self.ctl.approval is not None or self.ctl.laser_fault
        if monitor:
            self.raman.append("Opening the iHub project. No new USB check.")
            webbrowser.open(PROJECT)
        elif running(LAUNCHER):
            self.raman.append("A Portable Raman start or stop is already in progress.")
        else:
            self.raman.append("Checking the iHub connection before opening the project...")
            os.startfile(Path(__file__).resolve().parents[1] / "Start Portable Raman.cmd")

    def launch(self,axis):
        operation="grid_scan" if axis is None else "line_scan"
        self.before_operation(lambda:linked_dialog(self,operation,None,False,Future(),manual_axis=axis or "XY"))

    def review_scan(self,axis):
        if not self.ctl.usb.get("usb_ok") or not self.ctl.last_probe or time.monotonic()-self.ctl.last_probe>300:
            raise RuntimeError("Run Check USB first. Readings expire after five minutes.")
        plan=parse_plan(self.values,self.ctl.usb["axes"],axis)
        reviewed=self.ctl.review_home(plan)
        self.review_plan(plan,reviewed)

    def review_plan(self,plan,reviewed,*,linked=False,completion=None):
        focus_settings=None
        preset="Low"
        if isinstance(plan,ZeroPlan):
            name="Auto Focus"
            focus_settings=(plan.preset,plan.integration_ms)
            preset=f"{plan.preset.label} · {plan.integration_ms} ms"
            z_start=reviewed["counts"]["Z"]/COUNTS_PER_MM
            limits=(f"Z {plan.start:g}–{plan.maximum:g} mm · Step {plan.step:g} mm · Continuous {plan.settings_label}"
                    f" · XY fixed · Home from {z_start:.5f} mm (OFF) · ≤{plan.exposure_count} frames · {plan.light_timeout_s} s timeout"
                    " · Hold confirmed focus after OFF")
        elif isinstance(plan,ScanPlan):
            name=plan.label
            focus_settings=plan.continuous_settings
            preset=f"{plan.preset.label} · {plan.integration_ms} ms"
            xs,ys=zip(*plan.grid())
            source="Manual" if plan.manual else "Focus"
            count=plan.exposure_count
            limits=(f"Continuous XY · {plan.nx} × {plan.ny} = {count} {'point' if count == 1 else 'points'}"
                    f" · {plan.light_timeout_s} s timeout · X {min(xs):g}–{max(xs):g}"
                    f"  Y {min(ys):g}–{max(ys):g} · {source} Z {plan.sample_z:.5f} mm")
        else:
            name=f"{plan.nx}×{plan.ny} scan"
            z=plan.origin["Z"]
            xs,ys=zip(*plan.grid())
            limits=(f"X {min(xs):g}–{max(xs):g}  Y {min(ys):g}–{max(ys):g}  "
                    f"Z {z-plan.radius:g}–{z+plan.radius:g} → {plan.clearance:g} mm")
        def start():
            try:
                if completion is not None and completion.done():
                    raise RuntimeError("Campaign expired. Close this window.")
                code=self.ctl.approve(plan,reviewed,focus_settings=focus_settings)
                self.ctl.start(code,completion=completion)
            except Exception:
                if completion is not None and not completion.done():
                    completion.set_exception(RuntimeError(f"{name} could not start. Check the local controller."))
                raise
        route="Local + VT ARC folder" if linked else "Local only"
        if isinstance(plan,ScanPlan):
            scan="Grid Scan" if plan.operation=="grid_scan" else f"{plan.axis} Scan"
            caption=f"Confirm SOP, path & dose · Start {scan} · {preset}"
        else:
            limits="Home Z · "+limits
            caption=f"SOP verified · Start {name} · {preset}"
        self.footer_action(caption,f"{route} · {limits}",start,completion=completion)

    def capture_dark(self):
        ms=validate_integration(self.integration.get())
        self.ctl.dark(ms)

    def check_usb(self):
        if self.ctl.laser_fault:
            self.reset_power()
            if running(SDK):
                self.ctl.report(message="Verify OFF blocked. The Raman SDK is still in use. "
                                "No new laser reading. Keep the beam enclosed and verify hardware "
                                "shutdown on site. Verify OFF only reads the instrument.")
                return
            if not messagebox.askokcancel("Verify OFF · Read only",
                    self.ctl.recovery_notice()+"\n\n"
                    "Keep the beam enclosed. If shutdown is uncertain, use the hardware emergency procedure.\n\n"
                    "I am the operator on site and have verified safe shutdown under the lab procedure.\n\n"
                    "Read the laser state and axis positions to restore controls? "
                    "No enable, power change, motion or acquisition.",
                    default="cancel",icon="question",parent=self.root):
                return
            return self.ctl.check(cleared=True)
        return self.ctl.check()

    def cancel_laser_setup(self,reason):
        if self.laser_deadline is not None:
            waiting=self.pending_review is not None and self.pending_review.is_alive()
            self.clear_review()
            suffix=" Waiting for the read-only USB check to finish." if waiting else ""
            self.laser.append(f"Laser preparation cancelled. {reason}{suffix}")

    def laser_focus_out(self,event):
        if not self.foreground():
            self.cancel_laser_setup("Window lost focus. Power selection kept.")
            if self.ctl.snapshot()["state"]=="LASER_STARTING":
                self.ctl.laser_off("Window lost focus before ON")

    def local_window(self):
        return (self.foreground() and self.root.state() in ("normal","zoomed")
                and self.root.grab_current() is None)

    def prepare_laser(self):
        """Check the closed instrument. Completion can only make Laser ON available."""
        try:
            if not self.local_window():
                self.laser.append("Cannot prepare. Bring the main window to the front and close any dialogs.")
                return
            ms=validate_integration(self.integration.get())
            self.integration.set(str(ms))
            power=Power.require(CHECK_POWER.get(self.power.get()))
            if self.before_operation(lambda:self.review_laser_on(power,ms),manual=True) is None:
                self.laser.append("Cannot prepare. Wait for the current check or close the open review.")
                return
            self.laser_deadline=time.monotonic()+30
        except (RuntimeError,ValueError) as exc:
            self.laser.append(f"Cannot prepare. {exc}","error")
            return
        self.arm_laser_btn.state(["disabled"])
        self.off_btn.state(["!disabled"])
        self.laser.append(f"Checking SDK OFF and XYZ for {power.label}. Laser OFF cancels.")

    def before_operation(self,review,*,owner=None,manual=False):
        """Read hardware once for this review. Never issue or retry a motion here."""
        ctl=self.ctl
        with ctl.lock:
            if self.pending_review or self.review_panel is not None or self.laser_deadline is not None or self.startup_worker:
                return
            ctl._idle()
            if ctl.manual_marker.exists():
                raise RuntimeError("Unresolved laser shutdown. Verify OFF first.")
            if manual:
                thread=ctl.check_manual_position()
            else:
                ctl.check(automatic=True)
                thread=ctl.thread
            self.pending_review=thread
        def finish():
            if self.pending_review is not thread:
                return
            if thread.is_alive():
                self.root.after(100,finish)
                return
            self.pending_review=None
            self.safe(complete)
            if self.laser_deadline is not None and self.laser_ready is None:
                self.cancel_laser_setup("Check device feedback and window focus.")
        def complete():
            with ctl.lock:
                if (ctl.thread is not thread or ctl.state["state"]!="IDLE" or ctl.cancel.is_set()
                        or ctl.active or ctl.closing or ctl.approval or ctl.laser_fault
                        or not ctl.last_probe or ctl.manual_marker.exists()
                        or not ctl.usb.get("usb_ok") or ctl.usb["sensor"].get("laser_enabled") is not False):
                    return
                rows=ctl.usb["axes"]
                if set(rows)!=set(SERIALS) or any(r.get("moving") is not False or r["faults"]
                        or not r["enabled"] for r in rows.values()):
                    self.raman.append("Review blocked. Check stationary feedback on all axes.","error")
                    return
            if (self.root.state() not in ("normal","zoomed") or
                    (owner is not None and not owner.winfo_exists()) or self.root.grab_current() is not owner):
                return
            review()
        self.root.after(100,finish)
        return thread

    def edit_wheel_limits(self):
        rows=self.ctl.usb["axes"]
        bounds=self.wheel_limits or monitor_bounds(rows)
        win,grid=self.dialog("Manual wheel limits (mm)")
        fields={}
        for col,title in enumerate(("Axis","Position","Min","Max")):
            ttk.Label(grid,text=title).grid(row=0,column=col,padx=7)
        for i,a in enumerate(SERIALS,1):
            ttk.Label(grid,text=a).grid(row=i,column=0)
            ttk.Label(grid,text=f"{rows[a]['mm']:.5f}").grid(row=i,column=1,padx=7)
            fields[a]=[]
            for j,value in enumerate(bounds[a],2):
                v=tk.StringVar(win,value=str(value))
                fields[a].append(v)
                ttk.Entry(grid,textvariable=v,width=10,justify="center").grid(row=i,column=j,padx=4,pady=2)
        note=ttk.Label(grid,wraplength=340)
        note.grid(row=4,column=0,columnspan=4,pady=4)
        def apply():
            try:
                candidate={a:tuple(float(v.get()) for v in pair) for a,pair in fields.items()}
                WheelReview.review(rows,candidate)
            except (ValueError,RuntimeError) as exc:
                note.config(text=str(exc))
                return
            self.wheel_limits=candidate
            self.laser.append("Manual wheel limits updated for this window.")
            win.destroy()
        ttk.Button(grid,text="Cancel",command=win.destroy).grid(row=5,column=2)
        ttk.Button(grid,text="Apply",command=apply).grid(row=5,column=3)
        self.show(win)

    def manual_snapshot(self,power):
        """Validate the local operator's OFF and XYZ preflight."""
        ctl=self.ctl
        with ctl.lock:
            reviewed=ctl.reference_ready(power)
            worker,usb=ctl.thread,ctl.usb
            rows=usb["axes"]
            unhomed=[a for a in SERIALS if not rows[a]["homed"]]
            if unhomed:
                raise RuntimeError("Not homed · "+", ".join(unhomed)+". Verify clearance before Home.")
            bounds=self.wheel_limits or monitor_bounds(rows)
            wheel=WheelReview.review(rows,bounds)
        return reviewed,wheel,worker,usb

    def review_laser_on(self,power,ms):
        if self.laser_deadline is None:
            return
        if not self.local_window() or time.monotonic()>=self.laser_deadline:
            self.cancel_laser_setup("Window lost focus or the check expired.")
            return
        if self.power.get()!=power.label or self.integration.get().strip()!=str(ms):
            self.cancel_laser_setup("Power or integration changed.")
            return
        try:
            reviewed,wheel,worker,usb=self.manual_snapshot(power)
        except (RuntimeError,ValueError) as exc:
            self.cancel_laser_setup(str(exc))
            return
        bounds=wheel.bounds()
        limits="  ".join(f"{a} {lo:g}–{hi:g}" for a,(lo,hi) in bounds.items())
        self.laser_ready=ManualApproval(reviewed,wheel,ms,worker,usb)
        self.laser_deadline=time.monotonic()+30
        self.laser.append(f"Ready for Laser ON · {power.label} · Continuous 785 nm · Class 3B · {limits} mm.")

    def laser_on(self):
        """Consume the one-shot approval before dispatching a local ON click."""
        if self.laser_ready is None:
            return
        reviewed,wheel,ms,worker,usb=self.laser_ready
        valid=self.local_window() and time.monotonic()<self.laser_deadline
        self.clear_review()
        ctl=self.ctl
        with ctl.lock:
            if (not valid or self.power.get()!=reviewed[2].label or self.integration.get().strip()!=str(ms)
                    or ctl.thread is not worker or ctl.usb is not usb or ctl.cancel.is_set()
                    or ctl.state["state"]!="IDLE" or not self.local_window()
                    or not usb.get("usb_ok") or usb["sensor"].get("laser_enabled") is not False
                    or (self.wheel_limits or monitor_bounds(usb["axes"]))!=wheel.bounds()):
                raise RuntimeError("Approval expired or settings changed. Start cancelled.")
            self.start_manual(reviewed,wheel,ms)

    def start_manual(self,reviewed,wheel,ms):
        self.power.config(state="disabled")
        self.integration_box.config(state="disabled")
        self.ctl.last_ui_tick=time.monotonic()
        self.ctl.laser_on(reviewed,wheel=wheel,integration_ms=ms,
                          foreground=self.foreground)
        self.manual_controls(True)
        self.off_btn.state(["!disabled"])
        self.off_btn.focus_set()
        self.focus.set(False)
        self.plot.focus_mode=False
        self.plot.zoom=None
        self.show_frame(None,"",[])

    def show_transfer(self, session_id="", focus_id=""):
        """A linked step always receives the completed acquisition's exact ID."""
        current=self.root.grab_current()
        if focus_id and not session_id:
            raise RuntimeError("Missing measurement result. Nothing was queued.")
        state=self.ctl.snapshot()
        if self.ctl.active and state["state"]=="UPLOADING":
            sid=state["session_id"]
            return dict(status="BUSY",session_id=sid,
                        message=f"Transfer in progress for {sid}. Check the controller. No new upload queued.")
        if not session_id and current is not None and current is self.focus_dialog:
            return dict(status="BUSY",message="Auto Focus is open. No transfer added. "
                        "Connect the two nodes directly in a new run or select a saved session later.")
        if not session_id and self.ctl.focus_light is not None and state["state"]=="SCANNING":
            name=self.ctl.linked_scan.label if self.ctl.linked_scan else "Auto Focus"
            return dict(status="SCANNING",session_id=state["session_id"],
                        message=f"{name} {state['session_id']} is in progress. No transfer added.")
        if current is not None and current is self.transfer_dialog and not session_id:
            current.lift()
            return dict(status="SELECT",message="Choose a session in the open Globus Transfer window.")
        self.require_desktop_idle("Globus Transfer")
        try:
            rows=transfer.results(self.ctl.data,session_id)
        except OSError:
            raise RuntimeError("Cannot read the Raman sessions folder.") from None
        if session_id:
            if focus_id and rows[0]["kind"] not in ("Auto Focus","Line Scan","Grid Scan"):
                raise RuntimeError("Expected a completed Auto Focus, Line Scan or Grid Scan.")
            return self.queue_transfer(rows[0],wait=True)

        win,panel=self.dialog("Globus Transfer")
        self.transfer_dialog=win
        ttk.Label(panel,text="VT ARC Projects   "+transfer.DESTINATION).pack(anchor="w",pady=(0,10))
        footer=ttk.Frame(panel)
        footer.pack(side="bottom",fill="x",pady=(12,0))
        ttk.Button(footer,text="Close",command=win.destroy).pack(side="right")
        if not rows:
            message=("No completed Raman results to transfer. Finish a scan or save a Single Scan "
                     "and end manual acquisition. Interrupted and unconfirmed runs stay local.")
            ttk.Label(panel,text=message,wraplength=495,justify="left").pack(anchor="w")
            self.show(win)
            return dict(status="EMPTY",message=message)

        table=ttk.Treeview(panel,columns=("session","kind","status"),show="headings",
                          height=min(10,len(rows)),selectmode="browse")
        for key,label,width in (("session","Session ID",330),("kind","Measurement",135),
                                ("status","Last record",138)):
            table.heading(key,text=label,anchor="w")
            table.column(key,width=width)
        scroll=ttk.Scrollbar(panel,orient="vertical",command=table.yview)
        table.configure(yscrollcommand=scroll.set)
        detail=ttk.Label(panel,text="Select a session to upload or check its transfer.",wraplength=600)
        detail.pack(side="bottom",anchor="w",pady=(8,0))
        scroll.pack(side="right",fill="y")
        table.pack(fill="both",expand=True)
        choices={row["folder"].name:row for row in rows}
        for sid,row in choices.items():
            table.insert("", "end", iid=sid, values=(sid,row["kind"],row["status"]))
        def select(event):
            if not table.selection():
                submit.state(["disabled"])
                return
            row=choices[table.selection()[0]]
            status=row["status"]
            submit.configure(text={"READY":"Upload folder","ZIP ONLY":"Upload folder","FAILED":"Retry Upload"}.get(status,"Check task"))
            submit.state(["disabled" if status=="SUCCEEDED" else "!disabled"])
            detail.configure(text=("The earlier ZIP will be kept. Upload a separate folder." if status=="ZIP ONLY" else
                                  "Globus task  "+row["task_id"] if row["task_id"] else
                                  "Uses the existing PCL Globus CLI login."))
        def send():
            if table.selection():
                sid=table.selection()[0]
                try:
                    result=self.queue_transfer(transfer.results(self.ctl.data,sid)[0])
                except (OSError,RuntimeError) as exc:
                    detail.configure(text=str(exc))
                    return
                if result["status"]=="QUEUED":
                    win.destroy()
                else:
                    detail.configure(text=result["message"])
        submit=ttk.Button(footer,text="Upload folder",command=lambda:self.safe(send),state="disabled")
        submit.pack(side="right",padx=6)
        table.bind("<<TreeviewSelect>>",select)
        self.show(win)
        recent="\n".join(f"{r['folder'].name}   {r['kind']}   {r['status']}  {r['task_id']}" for r in rows[:5])
        return dict(status="SELECT",message="Choose a session on the instrument PC or close the dialog and run with its exact "
                    "session_id. No upload queued. Recent results\n"+recent)

    def queue_transfer(self,row,*,wait=False):
        sid=row["folder"].name
        path=transfer.DESTINATION+sid+"/"
        if row["status"]=="SUCCEEDED":
            return dict(status="SUCCEEDED",session_id=sid,task_id=row["task_id"],arc_path=path,
                        message=f"SUCCEEDED per saved receipt. {path} · {row['task_id']}. No duplicate sent.")
        if wait:
            done=Future()
            done.set_running_or_notify_cancel()
            self.ctl.retry(row["folder"],completion=done)
            return done
        self.ctl.retry(row["folder"])
        return dict(status="QUEUED",session_id=sid,arc_path=path,
                    message=f"QUEUED · {path}. Check the controller for sign-in and final status. "
                            "Only SUCCEEDED confirms transfer.")

    def open_data(self):
        self.ctl.data.mkdir(parents=True,exist_ok=True)
        os.startfile(self.ctl.data)

    def toggle_plot(self):
        self.follow_plot=not self.follow_plot
        self.follow_btn.config(text="Auto Plot: ON" if self.follow_plot else "Auto Plot: OFF")
        self.laser.append("Display follows incoming scan spectra." if self.follow_plot else
                           "Scan plot frozen. Acquisition continues independently.")
        if self.follow_plot and self.ctl.frame is not None:
            self.draw_once()

    def draw_once(self):
        with self.ctl.lock:
            frame,kind,curve=self.ctl.frame,self.ctl.display_kind,list(self.ctl.history)
        if frame is not None:
            self.show_frame(frame,kind,curve)
        elif self.plot.frame is not None:
            self.plot.render()
        else:
            self.open_spectrum()

    def change_display(self):
        if self.plot.full_range!=self.full_range.get():
            self.plot.zoom=None
        self.plot.full_range=self.full_range.get()
        if not self.dark_box.instate(["disabled"]):
            self.plot.subtract=self.subtract_dark.get()
        self.plot.refresh_signal()

    def show_frame(self,frame,kind,history):
        # Reflect whether the actual file can be toggled. A corrected Viewer
        # file contains no reversible raw trace and must never be subtracted twice.
        paired=bool(frame and frame.get("dark_counts") is not None and not frame.get("dark_subtracted"))
        self.dark_box.state(["!disabled" if paired else "disabled"])
        self.subtract_dark.set(self.plot.subtract if paired else bool(frame and frame.get("dark_subtracted")))
        self.plot.update_frame(frame,kind,history)

    def open_spectrum(self):
        source=filedialog.askopenfilename(title="Open a saved spectrum",initialdir=self.ctl.data,
                                         filetypes=[("Raman spectra","*.json *.csv"),("Station frame","*.json"),
                                                    ("RamanSpectrumViewer","*.csv")],parent=self.root)
        if not source:
            return
        path=Path(source)
        data=load_frame(path)
        data.setdefault("phase","saved")
        self.focus.set(False)
        self.plot.focus_mode=False
        self.plot.zoom=None
        simulated=data.get("simulated") is True or "simulation" in (s.lower() for s in path.parts)
        prefix="Saved simulation" if simulated else "Saved frame"
        if data.get("format")=="RamanSpectrumViewer":
            prefix=f"Viewer · {data['frame_count']} frame(s)"
            self.raman.append(f"Viewer axis · {data['source_nm']:.5f} nm · mean of {data['frame_count']} frame(s).")
        elif data.get("legacy_axis"):
            self.raman.append("No saved axis. Using the nominal 785 nm table.")
        self.show_frame(data,prefix,[])
        self.raman.append(f"Loaded {path.name}. No exposure.")

    def analyze(self):
        if self.plot.frame is None:
            self.draw_once()
        if self.plot.frame is None:
            return
        if self.focus.get():
            self.focus.set(False)
            self.plot.switch(False)
        values=self.plot.values
        axis=self.plot.axis
        lo,hi=self.plot.zoom or self.plot.extent
        selected=peaks(values,axis,(lo,hi))
        self.plot.markers=selected
        self.plot.fit=None
        self.plot.render()
        self.raman.append(f"{self.plot.kind} · {self.plot.signal} · Peaks {lo:.1f}–{hi:.1f} cm⁻¹")
        if not selected:
            self.raman.append("No distinct peaks found.","warning")
        for i,contrast in selected:
            self.raman.append(f"{axis[i]:.2f} cm⁻¹   {values[i]:,.1f} counts   Δ {contrast:,.1f}")
        self.raman.append("Peak summary only. No material classification.")

    def show_usb(self,usb):
        sensor=usb.get("sensor",{})
        if sensor and (sensor.get("serial"),sensor.get("firmware"))!=getattr(self,"shown_sensor",None):
            self.shown_sensor=sensor.get("serial"),sensor.get("firmware")
            self.laser.append(f"{sensor['model']} · S/N {sensor['serial']} · Firmware {sensor['firmware']}")
            self.laser.append(f"{sensor['pixels']} pixels · {sensor['adc_bits']}-bit ADC.")
        rows=usb.get("axes",{})
        for a,r in rows.items():
            position=f"{r['mm']:.5f} mm" if r["homed"] else "Not homed"
            self.raman.append(f"{a}  {r['model']}  {r['serial']}  ·  {position}")
            for issue in r["issues"]:
                if issue!="Read-only mode. Set software travel limits for all three axes." and "homed" not in issue.lower():
                    self.raman.append(f"{a}  {issue}","error")
        if not usb.get("globus",{}).get("ok",True):
            self.raman.append(usb["globus"]["message"],"warning")

    def update_laser_heading(self,state,rows,idle_ready,preparing,fault,busy):
        light=self.ctl.focus_light
        scan=self.ctl.linked_scan
        if fault:
            hint="Verify OFF required"
        elif light is not None:
            name=scan.label if scan is not None else "Auto Focus"
            if light.record["off_verified"]:
                hint=f"{name} · SDK OFF"
            elif light.stopping():
                hint=f"{name} · Stopping"
            elif light.enabled.is_set():
                hint=f"SDK ON · {light.plan.preset.label} · {light.plan.integration_ms} ms"
            else:
                hint=f"{name} · Preparing"
        elif state in MANUAL_LASER:
            hint={"LASER_STARTING":"Starting · Laser OFF cancels",
                  "LASER_ENABLED":"SDK ON · "+self.power.get(),
                  "LASER_STOPPING":"OFF requested"}[state]
        elif self.laser_ready is not None:
            hint="Ready · Select Laser ON"
        elif preparing or state=="CHECKING_AXES":
            hint="Checking OFF and XYZ…"
        elif state=="CHECKING":
            hint="Checking USB…"
        elif busy:
            hint="Busy"
        elif active_limits(rows) or software_limits(rows):
            hint="Check travel limits"
        elif not idle_ready:
            hint="Check USB required"
        else:
            missing=" ".join(a for a,r in rows.items() if not r.get("homed"))
            hint="Not homed · "+missing if missing else "Arm Laser confirms local SOP"
        self.laser.heading.config(text="Laser Control  ·  "+hint)

    def manual_controls(self, manual):
        # An open file picker can intercept the OFF button while Tk still pumps events.
        for b in self.aux_controls:
            if b not in (self.stop_btn,self.off_btn):
                b.state(["disabled" if manual else "!disabled"])
        if manual:
            self.zero_btn.state(["disabled"])
            for b in self.idle_controls:
                b.state(["disabled"])

    def window_heartbeat(self):
        """Only the Tk event loop can acknowledge that the controls are responsive."""
        ctl = self.ctl
        visible = self.root.state() in ("normal", "zoomed")
        now = time.monotonic()
        if not visible:
            ctl.last_ui_tick = 0.
            if ctl.focus_light is not None or ctl.linked_scan is not None or ctl.live is not None:
                ctl.laser_off("Controller window hidden.")
            return
        # A late callback must never renew an expired scan before a worker sees it.
        if ctl.focus_light is not None and not ctl.cancel.is_set():
            issue = ctl.scan_ui_issue(now)
            if issue:
                ctl.laser_off(issue)
        ctl.last_ui_tick = now

    def poll_window(self):
        # Run both jobs on Tk. A blocked event loop cannot keep a laser session alive.
        ctl = self.ctl
        self.window_heartbeat()
        if time.monotonic() >= self.next_refresh:
            ctl.ui_phase = "refreshing controls"
            try:
                self.tick()
            except Exception:
                ctl.last_ui_tick = 0.
                ctl.laser_off("Controller refresh failed.")
                raise
            self.window_heartbeat()
            ctl.ui_phase = "waiting for window events"
            self.next_refresh = time.monotonic() + .120
        self.root.after(40 if ctl.focus_light is not None else 120, self.poll_window)

    def tick(self):
        with self.ctl.lock:
            s=self.ctl.snapshot()
            busy=self.ctl.active or self.ctl.approval is not None
            fault=self.ctl.laser_fault
            usb=self.ctl.usb
            fresh=bool(not fault and usb.get("usb_ok") and self.ctl.last_probe and time.monotonic()-self.ctl.last_probe<=300)
            rows=self.ctl.motion_rows or usb.get("axes",{})
            active_axis=self.ctl.motion_axis
            frame,kind,history=self.ctl.frame,self.ctl.display_kind,list(self.ctl.history)
            live=self.ctl.live
            focusing=self.ctl.focus_light is not None
            linked=self.ctl.linked_scan is not None
            preview,saving=live.status() if live is not None else (False,False)
            events=list(self.ctl.events)
            self.ctl.events.clear()
        if self.review_panel is not None and (busy or fault or s["state"]!="IDLE" or not fresh
                or self.root.focus_displayof() is None):
            self.clear_review()
        if self.laser_deadline is not None:
            if not self.local_window():
                self.cancel_laser_setup("Window lost focus. Power selection kept.")
            elif time.monotonic()>=self.laser_deadline:
                self.cancel_laser_setup("The 30-second window expired.")
            elif self.laser_ready is not None and (busy or fault or not fresh or s["state"]!="IDLE"
                    or usb is not self.laser_ready.usb or self.ctl.thread is not self.laser_ready.worker
                    or self.ctl.last_probe!=self.laser_ready.reviewed[0] or self.ctl.cancel.is_set()):
                self.cancel_laser_setup("Device state changed.")
        if s["state"]=="LASER_STARTING" and not self.foreground():
            self.ctl.laser_off("Window lost focus before ON")
        reviewing=self.review_panel is not None
        preparing=self.laser_deadline is not None
        busy=busy or reviewing or preparing or self.pending_review is not None
        if self.network!=self.last_network:
            self.last_network=self.network
            self.hub.config(text="iHub broker  ·  "+self.network)
            self.raman.append("iHub broker  ·  "+self.network)
        if usb and usb is not self.last_usb:
            self.last_usb=usb
            self.show_usb(usb)
        for stamp,state,text in events:
            log=self.laser if state.startswith("LASER_") or state in ("CHECKING","USB_ERROR","DARK","DARK_SAVED") or "laser off" in text.lower() or "SDK readback" in text or text.startswith("Auto Focus · SDK") else self.raman
            level="error" if state in ("ERROR","LASER_FAULT","USB_ERROR","UPLOAD_PENDING","FAILED","LIMIT_ACTIVE") else ""
            if state == "LASER_FAULT" and text.startswith(OFF_REVIEW):
                level = "verify off"
            log.append(text,level,stamp)
        if frame is not self.last_frame:
            self.last_frame=frame
            if s["state"]=="DARK_SAVED" and frame and frame.get("phase")=="dark":
                self.dark_btn.config(text="Capture Dark")
                self.tools.after_idle(self.tools.wrap)
            if frame is None:
                self.plot.zoom=None
            if self.follow_plot or (frame and frame.get("phase")=="manual") or kind in ("Dark reference","Silicon reference"):
                if kind in ("Dark reference","Silicon reference"):
                    self.focus.set(False)
                    self.plot.focus_mode=False
                    self.plot.zoom=None
                if kind=="Silicon reference":
                    self.plot.subtract=True
                self.ctl.ui_phase = "drawing the spectrum"
                self.show_frame(frame,kind,history)
                self.ctl.ui_phase = "refreshing controls"
                if kind=="Silicon reference" and frame:
                    self.plot.zoom=(460.,580.)
                    self.plot.render()
        state=s["state"]
        manual=state in MANUAL_LASER
        if self.await_reference and not busy:
            sid,self.await_reference=self.await_reference,None
            waiter,self.calibration_waiter=self.calibration_waiter,None
            if state=="REFERENCE_SAVED" and frame and frame.get("session_id")==sid:
                def resume():
                    if waiter is not None and waiter.done():
                        return
                    try:
                        spectrum_ui.calibration_dialog(self,completion=waiter,reference_id=sid)
                    except Exception:
                        if waiter is not None:
                            waiter.cancel()
                        raise
                self.root.after_idle(lambda:self.safe(resume))
            elif waiter is not None and not waiter.done():
                waiter.set_exception(RuntimeError(f"Calibration {state}. No upload. {s['message']}"))
        self.manual_controls(manual or focusing or linked or reviewing or preparing)
        enabled=state=="LASER_ENABLED" and live is not None and not fault
        idle_ready=(not busy and not fault and not self.pending_review and not self.ctl.closing
                    and usb.get("usb_ok") and self.ctl.last_probe and not active_limits(rows)
                    and not software_limits(rows))
        self.monitor_btn.configure(text=("Monitor: ON" if preview else "Monitor: OFF") if enabled else "Monitor")
        self.monitor_btn.state(["!disabled" if enabled and not saving else "disabled"])
        self.single_btn.state(["!disabled" if enabled and not saving and live.stable() else "disabled"])
        self.focus_box.state(["disabled" if manual or reviewing or preparing else "!disabled"])
        self.zero_btn.state(["!disabled" if not busy and not fault else "disabled"])
        if state=="CALIBRATING" or self.pending_review is not None:
            for b in self.aux_controls:
                if b is not self.stop_btn:
                    b.state(["disabled"])
        self.stages.refresh(rows,fresh,busy or fault or self.ctl.closing,state,active_axis)
        self.stages.usb_btn.config(text="Verify OFF" if fault else "Check USB")
        for b in self.idle_controls:
            b.state(["disabled" if busy or (fault and b is not self.stages.usb_btn) else "!disabled"])
        self.arm_laser_btn.state(["!disabled" if idle_ready else "disabled"])
        self.ld_btn.state(["!disabled" if self.laser_ready is not None else "disabled"])
        self.off_btn.state(["!disabled" if manual or focusing or linked or preparing else "disabled"])
        self.update_laser_heading(state,rows,idle_ready,preparing,fault,busy)
        if active_limits(rows) or software_limits(rows):
            for b in (self.scan_btn,self.line_btn):
                b.state(["disabled"])
        self.axis.config(state="disabled" if busy else "readonly")
        if enabled or any(tag in ("LASER_DISABLED","LASER_FAULT") for _,tag,_ in events):
            self.power_pending_reset=True
        if not busy and self.power_pending_reset:
            self.reset_power()
            self.power_pending_reset=False
        self.power.config(state="disabled" if busy or fault or self.pending_review else "readonly")
        self.integration_box.config(state="disabled" if busy or fault or self.pending_review else "normal")
        for button,visible in ((self.pause_btn,not focusing and state in ("SCANNING","SIMULATING")),
                               (self.resume_btn,state in ("PAUSING","PAUSED"))):
            if visible and not button.winfo_manager():
                button.pack(side="right",before=self.message,padx=6)
            elif not visible and button.winfo_manager():
                button.pack_forget()
        self.status.config(text=state.replace("_"," "),style=("Alert.TLabel" if state in (
            "ERROR","LASER_FAULT","LASER_ENABLED","LASER_STOPPING","USB_ERROR","FAILED","UPLOAD_PENDING","LIMIT_ACTIVE") else "TLabel"))
        self.counter.config(text=f"{s['point']} / {s['total']} points" if s["total"] else
                            (f"Axis {active_axis}" if active_axis else ("Busy" if busy else "Idle")))
        self.progress.config(maximum=max(1,s["total"]),value=s["point"])
        message=s["message"].splitlines()[0] if s["message"] else ""
        if self.laser_ready is not None:
            seconds=max(0,int(self.laser_deadline-time.monotonic()+.99))
            message=f"Ready · {self.power.get()} · {seconds} s to start. Laser OFF cancels."
        self.message.config(text=message)

    def check_startup_usb(self, request, ack, done, ok):
        """Acknowledge only a new, completed check from this controller."""
        ctl = self.ctl
        if request.wait():
            # A previous launcher may have timed out while its check was still active.
            self.startup_worker = None
            done.set(False)
            ok.set(False)
            ack.set()
            with ctl.lock:
                try:
                    if (not running(LAUNCHER) or self.root.grab_current() is not None
                            or self.pending_review or self.review_panel is not None or self.laser_deadline is not None
                            or ctl.laser_fault or ctl.manual_marker.exists()
                            or ctl.active or ctl.approval or ctl.closing
                            or ctl.state["state"] not in (
                                "IDLE", "USB_ERROR", "LASER_DISABLED", "DARK_SAVED",
                                "REFERENCE_SAVED", "SAVED_LOCAL", "SUCCEEDED", "UPLOAD_PENDING", "ACTIVE", "FOCUS_UNCONFIRMED")):
                        raise RuntimeError("Check the station state and open dialogs locally.")
                    ctl.check()
                    self.startup_worker = ctl.thread
                except (RuntimeError, OSError, tk.TclError) as exc:
                    self.raman.append(f"Startup USB check blocked. {exc}")
                    done.set()
            return
        if self.startup_worker is None:
            return
        with ctl.lock:
            if ctl.active and self.startup_worker is ctl.thread:
                return
            rows = ctl.usb.get("axes", {})
            passed = (self.startup_worker is ctl.thread and not ctl.active and not ctl.closing
                      and not ctl.laser_fault and ctl.state["state"] == "IDLE"
                      and ctl.usb.get("usb_ok") is True
                      and ctl.usb.get("sensor", {}).get("laser_enabled") is False
                      and set(rows) == {"X", "Y", "Z"}
                      and all(r.get("moving") is False for r in rows.values()))
            self.startup_worker = None
            ok.set(passed)
            done.set()

    def request_window(self, *, action="open_controller", session_id="", focus_id="", calibration_id=""):
        """Broker thread. Serialize requests on the desktop with local operations."""
        if self.shutdown.is_set():
            raise RuntimeError("The station is shutting down.")
        reply=Future()
        try:
            self.window_requests.put_nowait((reply,action,session_id,focus_id,calibration_id))
            return reply.result(timeout=5)
        except queue.Full:
            raise RuntimeError("Another request to show the controller is pending.") from None
        except TimeoutError:
            reply.cancel()
            raise RuntimeError("No desktop response. Check the controller before retrying.") from None

    def show_window(self):
        if self.root.state() in ("withdrawn","iconic"):
            self.root.deiconify()
        (self.root.grab_current() or self.root).lift()

    def show_acquisition(self,action,session_id,focus_id,calibration_id):
        self.require_desktop_idle(action.replace("_"," ").title())
        done=Future()
        if action=="calibration":
            if session_id:
                self.ctl.review_silicon_focus(session_id)
            spectrum_ui.calibration_dialog(self,completion=done,focused_session=session_id)
        elif action=="auto_focus":
            if calibration_id and (calibration_id!=self.ctl.calibration_id or not self.ctl.profile):
                raise RuntimeError("The linked calibration is no longer active. Restart the Campaign.")
            self.zero_dialog(from_ihub=True,focus_id=focus_id,calibration_id=calibration_id,completion=done)
        elif action in ("line_scan","grid_scan") and not session_id and not calibration_id:
            linked_dialog(self,action,None,bool(focus_id),done)
        else:
            plane=self.ctl.focus_plane
            if plane is None or plane.session_id!=session_id:
                raise RuntimeError("Connect the current successful Auto Focus directly or through Calibration.")
            if (plane.calibration_id!=calibration_id or
                    (calibration_id and (self.ctl.calibration_id!=calibration_id or not self.ctl.profile))):
                raise RuntimeError("The scan calibration does not match the confirmed Auto Focus.")
            linked_dialog(self,action,plane,bool(focus_id),done)
        return done

    def require_desktop_idle(self,title):
        if (self.root.grab_current() is not None or self.pending_review or self.review_panel is not None
                or self.laser_deadline is not None or self.startup_worker or running(STOPPING)):
            raise RuntimeError(f"Finish the current dialog or operation before opening {title}.")
        with self.ctl.lock:
            self.ctl._idle()
            if (self.ctl.manual_marker.exists() or self.ctl.live is not None
                    or self.ctl.motion_axis is not None or self.ctl.focus_light is not None):
                raise RuntimeError("Check the instrument and resolve the current operation first.")

    def watch_launcher(self,restore,request,blocked,usb):
        if request.wait() and running(STOPPING):
            try:
                if self.root.grab_current() is not None or self.pending_review or self.review_panel is not None or self.laser_deadline is not None:
                    raise RuntimeError("Close the open dialog or cancel manual review before shutting down.")
                if running(SDK):
                    raise RuntimeError("The Raman SDK is still in use. Check the instrument.")
                self.ctl.reserve_shutdown()
            except (RuntimeError, OSError, tk.TclError, KeyError) as exc:
                blocked.set()
                self.raman.append(f"Shutdown blocked. {exc}")
            else:
                self.external_shutdown=True
                self.shutdown.set()
                self.root.destroy()
                return
        try:
            reply,action,session_id,focus_id,calibration_id=self.window_requests.get_nowait()
        except queue.Empty:
            reply=None
        requested=reply is not None and reply.set_running_or_notify_cancel()
        if restore.wait() or requested:
            result=None
            try:
                self.show_window()
                if requested and action in ("calibration","auto_focus","line_scan","grid_scan"):
                    result=self.show_acquisition(action,session_id,focus_id,calibration_id)
                elif requested and action=="globus_transfer":
                    result=self.show_transfer(session_id,focus_id)
            except RuntimeError as exc:
                if requested:
                    reply.set_exception(exc)
            except tk.TclError:
                if requested:
                    reply.set_exception(RuntimeError("Could not show the controller window."))
            except Exception as exc:
                self.raman.append(f"Desktop request failed. {type(exc).__name__}","error")
                if requested:
                    reply.set_exception(RuntimeError("Desktop request failed. Check the controller."))
            else:
                if requested:
                    reply.set_result(result)
        self.check_startup_usb(*usb)
        self.root.after(350,self.watch_launcher,restore,request,blocked,usb)

    def connect(self,online):
        def notify(msg):
            self.network=msg
            online.set(msg=="Connected")
        if self.ctl.laser_fault:
            self.ctl.report(state="LASER_FAULT",message=self.ctl.recovery_notice())
        elif self.background or "--wait-for-usb" in sys.argv:
            self.ctl.report(message="USB not checked. Verify shutdown on site before Check USB.")
        elif "--launcher-check" not in sys.argv:
            self.ctl.check()
        self.listener=threading.Thread(target=ihub.serve,args=(self.ctl,self.shutdown,notify,self.request_window),daemon=True)
        self.listener.start()

    def quit(self):
        self.clear_review()
        with self.ctl.lock:
            self.ctl.stop()
            busy=self.ctl.active
            if not busy:
                if self.background:
                    if (self.root.grab_current() is not None or self.startup_worker is not None
                            or self.ctl.live is not None or self.ctl.motion_axis is not None
                            or self.ctl.focus_light is not None or running(SDK)):
                        self.raman.append("Finish the current operation or dialog before hiding.")
                        return
                    if self.ctl.laser_fault or self.ctl.manual_marker.exists():
                        self.raman.append("Shutdown needs verification. Use Verify OFF or Stop Portable Raman.")
                        return
                    self.ctl.last_probe=0
                    self.ctl.last_ui_tick=0.
                    if self.ctl.state["state"]=="IDLE":
                        self.ctl.report(message="USB check required. Verify shutdown on site before Check USB.")
                    self.root.withdraw()
                    return
                self.ctl.closing=True
                self.shutdown.set()
        if busy:
            if self.ctl.snapshot()["state"] in MANUAL_LASER:
                # Keep the window responsive and visible until the final readback.
                return
            self.raman.append("Task still active. Check the instruments and wait before closing.")
            return
        self.root.destroy()


def main():
    background="--background" in sys.argv
    with unique(STATION) as first, Signal(RESTORE) as restore:
        if running(STOPPING):
            return
        if not first:
            if not background:
                restore.set()
            return
        with (Signal(ONLINE,manual=True) as online, Signal(STOP_REQUEST) as request,
              Signal(STOP_BLOCKED) as blocked, usb_signals() as usb):
            root=tk.Tk()
            if background:
                root.withdraw()
            app=Station(root,Controller(),background=background)
            root.after(100,app.watch_launcher,restore,request,blocked,usb)
            app.connect(online)
            root.mainloop()
            app.listener.join(timeout=10)
            if app.external_shutdown and not app.listener.is_alive():
                with Signal(STOP_COMPLETE) as complete:
                    complete.set()


if __name__=="__main__":
    main()
