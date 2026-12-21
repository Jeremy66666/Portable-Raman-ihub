"""Windows desktop controller for the portable Raman station."""
import json
import os
import sys
import threading
import time
import tkinter as tk
import webbrowser
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from raman import appearance, ihub
from raman.appearance import BASE, INK, MUTED, PAPER
from raman.controller import Controller, MANUAL_LASER
from raman.manual import prepare
from raman.motion import SERIALS, ACTUATOR_MODEL, COUNTS_PER_MM, active_limits, software_limits, home_snapshot
from raman.plot import Chart, peaks
from raman.spectrometer import Power
from raman.workflow import AXIS, Plan
from raman.zero_focus import ZeroPlan
from raman.desktop import (PROJECT, STATION, ONLINE, RESTORE, STOPPING, STOP_REQUEST,
                           STOP_BLOCKED, STOP_COMPLETE, Signal, running, unique)

TITLE = "Laser + RamanAutofocus Controller"
FOCUS_MODES = {"Broadband": "broadband", "Silicon (520.7 cm⁻¹)": "silicon"}
CHECK_POWER = {power.label: power for power in Power}


class Toolbar(ttk.Frame):
    """Wrap whole control groups together on narrower displays."""
    def __init__(self,parent):
        super().__init__(parent)
        self.groups=[]
        self.layout=None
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
        row=col=used=0
        # Geometry managed per group to keep selector/action pairs together.
        for group,width in zip(self.groups,widths):
            if used and used+width>span:
                row+=1
                col=used=0
            group.place(x=used,y=row*33)
            used+=width+9
            col+=1
        self.configure(height=(row+1)*33)


class Log(ttk.Frame):
    def __init__(self,parent,title):
        super().__init__(parent)
        ttk.Label(self,text=title).pack(anchor="w",pady=(0,4))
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
    return Plan({a:r["mm"] for a,r in rows.items()},bounds,
                focus_mode=values.get("focus_mode","broadband"),**args).validate()


def zero_plan(rows, maximum, step, first="0", *, focus_mode="broadband"):
    home_snapshot(rows, from_zero=True)
    try:
        end,spacing,begin=float(maximum),float(step),float(first)
    except (ValueError,TypeError):
        raise ValueError("Enter a verified safe Z stop and coarse step in mm.") from None
    return ZeroPlan(dict(X=rows["X"]["mm"], Y=rows["Y"]["mm"], Z=0.),
                    end,spacing,begin,focus_mode=focus_mode).validate()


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


def home_notice(reviewed):
    current = (f'{reviewed["counts"]["Z"]/COUNTS_PER_MM:.5f} mm'
               if reviewed["z_homed"] else "unreferenced Z")
    cfg = reviewed["z_settings"]
    return (f"First: Home Z once from {current} with X and Y fixed.\n"
            f"Z {SERIALS['Z']} · Reverse · Switch {cfg['home_switch']} · Offset {cfg['home_offset']:,} counts\n"
            "Home can travel beyond the scan limits to reach the switch.\n"
            "I verified the full homing path, direction, settings and hardware stop.\n\n")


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
        ttk.Label(shortcuts,text="REAL MOTION").pack(side="left",padx=(0,7))
        for axis in SERIALS:
            button=station.button(shortcuts,"Home "+axis,lambda a=axis:self.request(a,"home"),
                                  False)
            button.state(["disabled"])
            self.buttons[axis,"home"]=button
        self.toggle_btn=station.button(shortcuts,"Manual Move ▾",self.toggle,False)
        self.usb_btn=station.button(shortcuts,"Check USB",station.check_usb)
        # Keep Stop in a fixed place as the status text changes.
        slot=ttk.Frame(shortcuts,width=135,height=30)
        slot.pack(side="left",padx=(3,0))
        self.summary=ttk.Label(slot,anchor="center")
        self.summary.place(relx=.5,rely=.5,anchor="center")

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
        ctl=self.station.ctl
        with ctl.lock:
            if not ctl.usb.get("usb_ok") or not ctl.last_probe or time.monotonic()-ctl.last_probe>300:
                raise RuntimeError("Run Check USB first. Readings expire after five minutes.")
            rows=ctl.usb["axes"]
        step,target,low,high=[self.fields[axis,key][0].get() for key in ("step","target","lo","hi")]
        command=prepare(axis,action,rows,step,target,low,high)
        note=travel_note({axis:rows[axis]})
        if messagebox.askokcancel("Confirm physical motion",command.confirmation()+("\n\n"+note if note else ""),
                default="cancel",icon="warning",parent=self.station.root):
            ctl.manual(command)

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
            hint="Select Check USB to refresh positions and enable controls."
        elif soft:
            hint="Check controller limit flags and stage settings on site."
        else:
            hint=f"Verify {ACTUATOR_MODEL} at {COUNTS_PER_MM:,} counts/mm. Set Min and Max before moving."
        self.hint.config(text=hint)
        for _,box in self.fields.values():
            box.state(["disabled" if busy else "!disabled"])
        unhomed=[]
        problems=[]
        for axis,labels in self.positions.items():
            row=rows.get(axis) if fresh or active else None
            if not row:
                status="Check USB"
            elif active==axis:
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
                unhomed.append(axis)
            elif axis in soft:
                status="Check limits"
            else:
                status="Homed"
            labels[0].config(text=status)
            labels[1].config(text=f"{row['counts']:,}" if row else "—")
            labels[2].config(text=f"{row['mm']:.5f}" if row and row["homed"] and
                             not (active==axis and state=="HOMING") else "—")
            for action in ("home","-","+","move"):
                allow=not limits and not busy and fresh and row and status in ("Homed","Not homed","Check limits") and (
                    action=="home" or (row["homed"] and axis not in soft))
                self.buttons[axis,action].state(["!disabled" if allow else "disabled"])
        if active:
            summary=f"{state.title()} {active}"
        elif state=="LASER_FAULT":
            summary="Locked"
        elif limits:
            summary="Limit: "+" ".join(limits)
        elif busy:
            summary="Controls locked"
        elif not fresh or set(rows)!=set(SERIALS):
            summary="Refresh USB"
        elif problems:
            summary="Check "+" ".join(problems)
        elif unhomed:
            summary="Not homed: "+" ".join(unhomed)
        elif soft:
            summary="Check limits: "+" ".join(soft)
        else:
            summary="All axes homed"
        self.summary.config(text=summary,style="Alert.TLabel" if limits and not active else "TLabel")


class Station:
    def __init__(self,root,ctl):
        self.root,self.ctl=root,ctl
        self.shutdown=threading.Event()
        self.external_shutdown=False
        self.network="Connecting"
        self.last_network=None
        self.last_usb=None
        self.last_frame=None
        self.monitor=True
        self.focus=tk.BooleanVar(value=False)
        self.ticket=tk.StringVar()
        self.idle_controls=[]
        self.aux_controls=[]
        self.values={a+side:"" for a in "XYZ" for side in ("lo","hi")}
        self.values.update(nx="1",ny="1",dx="0.05",dy="0.05",radius="0.08",clearance="",focus_mode="silicon")
        root.title(TITLE)
        sw,sh=root.winfo_screenwidth(),root.winfo_screenheight()
        width,height=min(1920,sw-44),min(890,sh-96)
        root.geometry(f"{width}x{height}+{max(0,(sw-width)//2)}+{max(0,(sh-height)//3)}")
        root.minsize(900,590)
        root.protocol("WM_DELETE_WINDOW",self.quit)
        root.bind("<Escape>",lambda event:ctl.laser_off())
        root.bind("<Unmap>",lambda event:ctl.laser_off() if event.widget is root else None,add="+")
        appearance.configure(root)
        body=ttk.Frame(root,padding=(10,9,10,5))
        body.pack(fill="both",expand=True)
        self.bar=Toolbar(body)
        self.bar.pack(fill="x")
        self.stages=StagePanel(body,self)
        g=self.bar.group()
        self.stop_btn=self.button(g,"Stop",ctl.stop,False)
        self.pause_btn=self.button(g,"Pause",ctl.pause,False)
        self.resume_btn=self.button(g,"Resume",self.resume,False)
        g=self.bar.group()
        ttk.Label(g,text="Power").pack(side="left",padx=(0,5))
        self.power=ttk.Combobox(g,state="readonly",values=tuple(CHECK_POWER),width=14,font=BASE)
        self.power_pending_reset=False
        self.power.set(Power.LOW.label)
        self.power.pack(side="left",padx=(0,5))
        self.ld_btn=self.button(g,"Laser ON",self.laser_on)
        self.off_btn=self.button(g,"Laser OFF",ctl.laser_off,False)
        g=self.bar.group()
        self.button(g,"Capture Dark",self.capture_dark)
        self.button(g,"Draw Once",self.draw_once,False)
        self.tools=Toolbar(body)
        self.tools.pack(fill="x",pady=(2,3))
        g=self.tools.group()
        ttk.Label(g,text="Scans: Low").pack(side="left",padx=(0,7))
        self.zero_btn=self.button(g,"Auto Focus",self.zero_dialog)
        self.scan_btn=self.button(g,"Grid Scan",lambda:self.launch(None))
        g=self.tools.group()
        self.axis=ttk.Combobox(g,state="readonly",values=("Y axis","X axis"),width=7,font=BASE)
        self.axis.current(0)
        self.axis.pack(side="left",padx=(0,4))
        self.line_btn=self.button(g,"1D Scan",lambda:self.launch(self.axis.get()[0]))
        g=self.tools.group()
        self.button(g,"Scan Setup...",self.setup)
        g=self.tools.group()
        self.monitor_btn=self.button(g,"Monitor: ON",self.toggle_monitor,False)
        self.button(g,"Analyze Latest",self.analyze,False)
        g=self.tools.group()
        self.arm_btn=self.button(g,"Arm iHub",self.arm_options)
        self.button(g,"Open iHub",lambda:webbrowser.open(PROJECT),False)
        g=self.tools.group()
        self.button(g,"Globus Login",ctl.login)
        self.button(g,"Retry Upload",self.retry)
        self.button(g,"Open Data",self.open_data,False)
        self.button(self.tools.group(),"Open Spectrum...",self.open_spectrum)
        ttk.Checkbutton(self.tools.group(),text="Focus curve",variable=self.focus,
                        command=lambda:self.plot.switch(self.focus.get())).pack(side="left",pady=5)
        ttk.Separator(body).pack(fill="x",pady=(0,6))
        self.approval_row=ttk.Frame(body)
        ttk.Label(self.approval_row,text="One-time iHub code").pack(side="left")
        ttk.Entry(self.approval_row,textvariable=self.ticket,state="readonly",font=appearance.LARGE,
                  width=18,justify="center").pack(side="left",padx=9)
        self.expires=ttk.Label(self.approval_row)
        self.expires.pack(side="left")
        footer=ttk.Frame(body)
        footer.pack(side="bottom",fill="x",pady=(6,0))
        self.status=ttk.Label(footer)
        self.status.pack(side="left")
        self.hub=ttk.Label(footer)
        self.hub.pack(side="right",padx=5)
        self.progress=ttk.Progressbar(footer,length=112,mode="determinate")
        self.progress.pack(side="right",padx=8)
        self.counter=ttk.Label(footer)
        self.counter.pack(side="right")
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
        self.laser.append("Power applies to Laser ON. Auto Focus and scans use Low.")
        self.laser.append("Laser OFF or Esc ends manual control.")
        self.laser.append("100 ms integration · 200 ms cycle.")
        self.raman.append("Auto Focus searches along Z with X and Y fixed. Use Scan Setup for grids and lines.")
        self.raman.append("Globus destination  /pcl_photonics/raman_workflows/")
        self.tick()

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
            if self.ctl.snapshot()["state"] in MANUAL_LASER:
                self.ctl.laser_off()
                self.laser.append(f"OFF requested. Verify hardware shutdown. {exc}","error")
                return
            self.raman.append(str(exc),"error")
            messagebox.showwarning(TITLE,str(exc),parent=self.root)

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
        values={k:tk.StringVar(value=v) for k,v in self.values.items() if k!="focus_mode"}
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
        ttk.Label(group,text="Focus signal").grid(row=3,column=0,sticky="w",padx=7)
        mode=ttk.Combobox(group,state="readonly",values=tuple(FOCUS_MODES),width=23,font=BASE)
        mode.current(tuple(FOCUS_MODES.values()).index(self.values["focus_mode"]))
        mode.grid(row=3,column=1,columnspan=3,sticky="w",padx=7,pady=5)
        ttk.Label(group,text="Home Z once before scanning. The safe Z range must include zero.\n"
                  "The current position is the first XY point and Z search center.\n"
                  "Set 1 × 1 for Z only. The stage returns to Clearance Z after each point.\n"
                  "Each point uses 5 coarse frames, 5 fine frames and 1 repeat.").grid(
                  row=4,columnspan=4,padx=7,pady=(7,2),sticky="w")
        def apply():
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
                messagebox.showwarning("Scan Setup","Check numeric entries. Use 1–100 points and a Z radius of 0.016–1 mm.",parent=win)
                return
            config["focus_mode"]=FOCUS_MODES[mode.get()]
            self.values=config
            self.stages.sync_limits()
            self.raman.append(f"{mode.get()} autofocus · Grid {config['nx']} × {config['ny']}, Z ±{config['radius']} mm.")
            win.destroy()
        ttk.Button(panel,text="Cancel",command=win.destroy).pack(side="right")
        ttk.Button(panel,text="Apply",command=apply).pack(side="right",padx=6)
        ttk.Label(panel,text="Apply saves settings only. No motion.").pack(side="left")
        self.show(win)

    def zero_dialog(self):
        win,panel=self.dialog("Auto Focus")
        ttk.Label(panel,text="Fixed X and Y    ·    Home Z first    ·    Low power").pack(anchor="w")
        ttk.Label(panel,text="Scan the approved Z range and refine the strongest signal.\n"
                  "Confirm the focus with a repeat, then return to zero.").pack(anchor="w",pady=(5,10))
        zrow=self.ctl.usb.get("axes",{}).get("Z")
        if zrow and self.ctl.last_probe and time.monotonic()-self.ctl.last_probe<=300:
            advice=travel_note({"Z":zrow})
            if advice:
                ttk.Label(panel,text=advice,wraplength=435).pack(anchor="w",pady=(0,7))
        box=ttk.LabelFrame(panel,text="Live search",padding=10)
        box.pack(fill="x")
        limit=tk.StringVar(value="")
        first=tk.StringVar(value="0.1")
        step=tk.StringVar(value="0.04")
        for i,(label,var) in enumerate((("First sample (mm)",first),("Safe Z stop (mm)",limit),("Coarse step (mm)",step))):
            ttk.Label(box,text=label).grid(row=i,column=0,sticky="w",padx=5,pady=3)
            ttk.Entry(box,width=11,textvariable=var,font=BASE).grid(row=i,column=1,padx=6)
        ttk.Label(box,text="Use 0 to sample at home.").grid(row=0,column=2,sticky="w")
        ttk.Label(box,text="Leave a collision margin.").grid(row=1,column=2,sticky="w")
        ttk.Label(box,text="0.02 to 0.10 mm").grid(row=2,column=2,sticky="w")
        signal=tk.StringVar(value="Broadband")
        ttk.Label(box,text="Focus signal").grid(row=3,column=0,sticky="w",padx=5,pady=3)
        ttk.Combobox(box,textvariable=signal,values=tuple(FOCUS_MODES),state="readonly",
                     width=23,font=BASE).grid(row=3,column=1,columnspan=2,sticky="w",padx=6,pady=3)
        note=ttk.Label(box,text="",wraplength=460,justify="left")
        note.grid(row=4,column=0,columnspan=3,pady=(8,4),sticky="w")
        def plan_now():
            with self.ctl.lock:
                self.ctl._idle()
                if (not self.ctl.usb.get("usb_ok") or not self.ctl.last_probe or
                        time.monotonic()-self.ctl.last_probe>300):
                    raise ValueError("Run Check USB before a live search.")
                plan=zero_plan(self.ctl.usb["axes"],limit.get(),step.get(),first.get(),
                               focus_mode=FOCUS_MODES.get(signal.get()))
                return plan,self.ctl.review_home(plan)
        def review(remote):
            try:
                plan,reviewed=plan_now()
                if remote and self.network!="Connected":
                    raise RuntimeError("Connect to iHub before arming a run.")
                action="Arm one iHub run" if remote else "Start a live Z search"
                if not messagebox.askokcancel("Confirm Z motion and laser exposure",
                        f"{action}?\n\n{home_notice(reviewed)}"
                        f"Focus signal: {signal.get()}. X and Y locked at {plan.origin['X']:.5f}, {plan.origin['Y']:.5f} mm.\n"
                        f"From zero, sample Z {plan.start:g} to {plan.maximum:g} mm, then refine inside this interval.\n"
                        "The controller may report only a lower limit after Home.\n"
                        f"I independently verified the {plan.maximum:g} mm software stop and collision margin.\n"
                        f"Up to {plan.exposure_count} LOW exposures. Emission can exceed 100 ms per frame.\n"
                        "Return to 0 after success. A stopped or failed search may remain away from zero.\n"
                        "Completed data will transfer to /pcl_photonics/raman_workflows/.\n\n"
                        f"I verified {COUNTS_PER_MM:,} counts/mm, the entire travel path, and that\n"
                        "decreasing Z to zero moves away from the sample safely. I am the trained\n"
                        "operator on site. I verified the enclosure, reflected beam containment,\n"
                        "interlocks, protective equipment and emergency stop. I will stay on site.",
                        default="cancel",icon="warning",parent=win):
                    return
                code=self.ctl.approve(plan,reviewed)
                win.destroy()
                if not remote:
                    self.ctl.start(code)
            except (RuntimeError,ValueError) as exc:
                messagebox.showwarning("Auto Focus",str(exc),parent=win if win.winfo_exists() else self.root)
        actions=ttk.Frame(box)
        actions.grid(row=5,column=0,columnspan=3,sticky="e",pady=(5,0))
        arm=ttk.Button(actions,text="Review for iHub...",command=lambda:review(True))
        arm.pack(side="left",padx=5)
        start=ttk.Button(actions,text="Review live search...",command=lambda:review(False))
        start.pack(side="left")
        def update(*_):
            try:
                plan,_=plan_now()
                note.config(text=f"{plan.intervals+1} coarse + 11 fine + 1 repeat · Up to {plan.exposure_count} LOW exposures.")
                enabled=True
            except (RuntimeError,ValueError) as exc:
                note.config(text=str(exc))
                enabled=False
            start.state(["!disabled" if enabled else "disabled"])
            arm.state(["!disabled" if enabled and self.network=="Connected" else "disabled"])
        for v in (limit,step,first,signal):
            v.trace_add("write",update)
        update()
        bottom=ttk.Frame(panel)
        bottom.pack(fill="x",pady=(12,0))
        ttk.Button(bottom,text="Cancel",command=win.destroy).pack(side="right")
        self.show(win)

    def arm_options(self):
        if self.network!="Connected":
            raise RuntimeError("Connect to iHub before arming a remote run.")
        win,panel=self.dialog("Arm iHub")
        ttk.Label(panel,text="Choose a plan to review before issuing a one-time code.").pack(pady=(0,12))
        def choose(axis):
            win.destroy()
            self.safe(lambda:self.launch(axis,True))
        axis=self.axis.get()[0]
        ttk.Button(panel,text="2D grid",command=lambda:choose(None)).pack(side="left")
        ttk.Button(panel,text=f"1D scan · {axis} axis",command=lambda:choose(axis)).pack(side="left",padx=7)
        ttk.Button(panel,text="Cancel",command=win.destroy).pack(side="right")
        self.show(win)

    def launch(self,axis,remote=False):
        if not self.ctl.usb.get("usb_ok") or not self.ctl.last_probe or time.monotonic()-self.ctl.last_probe>300:
            raise RuntimeError("Run Check USB first. Readings expire after five minutes.")
        plan=parse_plan(self.values,self.ctl.usb["axes"],axis)
        reviewed=self.ctl.review_home(plan)
        z=plan.origin["Z"]
        xs,ys=zip(*plan.grid())
        mode="Z autofocus only" if plan.nx*plan.ny==1 else (f"Line scan on {axis}" if axis else "2D scan")
        warning="Authorize one iHub run within five minutes" if remote else "Start a live scan immediately"
        if messagebox.askokcancel("Confirm motion and laser exposure",
            f"{warning}?\n\n{home_notice(reviewed)}"
            f"{mode}   ·   {plan.nx} × {plan.ny} points   ·   {plan.focus_mode}\n"
            f"X  {min(xs):.5f} to {max(xs):.5f} mm\nY  {min(ys):.5f} to {max(ys):.5f} mm\n"
            f"Z  {z-plan.radius:.5f} to {z+plan.radius:.5f} mm\nClearance Z  {plan.clearance:g} mm\n"
            "Returns to Clearance Z after each confirmed point.\n"
            "11 LOW exposures per point. Emission can exceed 100 ms integration.\n"
            "Completed data will transfer to /pcl_photonics/raman_workflows/.\n\n"
            f"I have verified the axes, {COUNTS_PER_MM:,} counts/mm scale, entire travel path, "
            "laser enclosure, interlocks and emergency stop. I will stay at the instrument.",
            parent=self.root,default="cancel",icon="warning"):
            code=self.ctl.approve(plan,reviewed)
            if not remote:
                self.ctl.start(code)

    def resume(self):
        if self.ctl.snapshot()["simulated"] or messagebox.askokcancel("Resume live scan",
                "Verify the stage position, laser protection and clearances before resuming.",
                default="cancel",icon="warning",parent=self.root):
            self.ctl.resume()

    def capture_dark(self):
        if messagebox.askokcancel("Capture Dark","Shield the optical path according to the lab procedure.\n"
                "Capture one 100 ms dark frame with the laser disabled?\n"
                "No stage motion or upload.",default="cancel",parent=self.root):
            self.ctl.dark()

    def check_usb(self):
        if self.ctl.laser_fault:
            self.power.set(Power.LOW.label)
            if not messagebox.askokcancel("Verify OFF · Read only",
                    self.ctl.recovery_notice()+"\n\n"
                    "Keep the beam enclosed. If shutdown is uncertain, use the hardware emergency procedure.\n\n"
                    "I am the operator on site and have verified safe shutdown under the lab procedure.\n\n"
                    "Read the laser state and axis positions to restore controls? "
                    "No enable, power change, motion or acquisition.",
                    default="cancel",icon="warning",parent=self.root):
                return
            return self.ctl.check(cleared=True)
        return self.ctl.check()

    def review_laser_on(self):
        try:
            power=Power.require(CHECK_POWER.get(self.power.get()))
            reviewed=self.ctl.reference_ready(power)
        except Exception:
            self.power.set(Power.LOW.label)
            raise
        text=(f"{power.label} nominal · up to {power.value[2]:g} mW at 25 °C\n"
              "Manual emission until Laser OFF, Esc or Stop. No countdown.\n"
              "Stay at the controls. No spectrum will be recorded.\n"
              "No motion, upload or automatic retry.\n\n"
              "Class 3B · Invisible 785 nm laser. USB delays can prolong emission.\n"
              "The SDK reads settings only. Keep the beam and reflections enclosed.\n\n"
              "I am the trained operator on site. I have resolved the previous indicator discrepancy "
              "and verified the enclosure, sample safety, interlocks, protective equipment "
              "and independent hardware shutdown for this power under the lab procedure. "
              "I will verify shutdown at the instrument.\n\n"
              f"Enable manual emission at {power.label}?")
        opened=time.monotonic()
        try:
            if not messagebox.askokcancel(f"Laser ON · {power.label}",text,default="cancel",
                                          icon="warning",parent=self.root):
                return None
            if time.monotonic()-opened>60 or self.power.get()!=power.label:
                raise RuntimeError("Confirmation expired or power changed. Review again.")
            self.power_pending_reset=True
            self.power.config(state="disabled")
            return reviewed
        finally:
            if not self.power_pending_reset:
                self.power.set(Power.LOW.label)

    def laser_on(self):
        reviewed=self.review_laser_on()
        if reviewed is None:
            return
        if self.root.state() not in ("normal","zoomed"):
            raise RuntimeError("Restore the station window before manual control.")
        self.ctl.last_ui_tick=time.monotonic()
        self.ctl.laser_on(reviewed)
        self.manual_controls(True)
        self.off_btn.focus_set()
        # A diagnostic never produces a spectrum. Clear even a frozen or opened file.
        self.focus.set(False)
        self.plot.focus_mode=False
        self.plot.zoom=None
        self.plot.update_frame(None,"",[])

    def retry(self):
        directory=filedialog.askdirectory(title="Select a completed live session",initialdir=self.ctl.data,mustexist=True)
        if directory:
            self.ctl.retry(Path(directory))

    def open_data(self):
        self.ctl.data.mkdir(parents=True,exist_ok=True)
        os.startfile(self.ctl.data)

    def toggle_monitor(self):
        self.monitor=not self.monitor
        self.monitor_btn.config(text="Monitor: ON" if self.monitor else "Monitor: OFF")
        self.laser.append("Display follows incoming spectra." if self.monitor else
                           "Plot frozen. Acquisition continues independently.")
        if self.monitor and self.ctl.frame is not None:
            self.draw_once()

    def draw_once(self):
        with self.ctl.lock:
            frame,kind,curve=self.ctl.frame,self.ctl.display_kind,list(self.ctl.history)
        if frame is not None:
            self.plot.update_frame(frame,kind,curve)
        elif self.plot.frame is not None:
            self.plot.render()
        else:
            self.open_spectrum()

    def open_spectrum(self):
        source=filedialog.askopenfilename(title="Open a saved spectrum",initialdir=self.ctl.data,
                                         filetypes=[("Raman frame","*.json")],parent=self.root)
        if not source:
            return
        path=Path(source)
        data=json.loads(path.read_text(encoding="utf-8-sig"))
        raw=data.get("counts") if isinstance(data,dict) else None
        if not isinstance(raw,list) or len(raw)!=len(AXIS) or any(type(p)!=int or not 0<=p<=65535 for p in raw):
            raise ValueError("Choose a point, focus or dark JSON file containing 2,048 detector counts.")
        data.setdefault("phase","saved")
        self.focus.set(False)
        self.plot.focus_mode=False
        self.plot.zoom=None
        simulated=data.get("simulated") is True or "simulation" in (s.lower() for s in path.parts)
        prefix="Saved simulation" if simulated else "Saved frame"
        self.plot.update_frame(data,prefix,[])
        self.raman.append(f"Loaded {path.name}. No exposure.")

    def analyze(self):
        if self.plot.frame is None:
            self.draw_once()
        if self.plot.frame is None:
            return
        if self.focus.get():
            self.focus.set(False)
            self.plot.switch(False)
        values=self.plot.frame["counts"]
        selected=peaks(values)
        self.plot.markers=selected
        self.plot.reset()
        self.raman.append(f"{self.plot.kind} · Raw local peaks, 250–2400 cm⁻¹")
        if not selected:
            self.raman.append("No distinct peaks found.","warning")
        for i,contrast in selected:
            self.raman.append(f"{AXIS[i]:.2f} cm⁻¹   {values[i]:,} counts   Δ {contrast:,}")
        self.raman.append("Peak summary only. No material classification.")

    def show_usb(self,usb):
        sensor=usb.get("sensor",{})
        if sensor:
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

    def manual_controls(self, manual):
        # An open file picker can intercept the OFF button while Tk still pumps events.
        for b in self.aux_controls:
            if b not in (self.stop_btn,self.off_btn,self.pause_btn,self.resume_btn):
                b.state(["disabled" if manual else "!disabled"])
        self.off_btn.state(["!disabled" if manual else "disabled"])
        if manual:
            for b in self.idle_controls:
                b.state(["disabled"])

    def tick(self):
        with self.ctl.lock:
            s=self.ctl.snapshot()
            busy=self.ctl.active or self.ctl.approval is not None
            fault=self.ctl.laser_fault
            usb,token=self.ctl.usb,self.ctl.approval
            fresh=bool(not fault and usb.get("usb_ok") and self.ctl.last_probe and time.monotonic()-self.ctl.last_probe<=300)
            rows=self.ctl.motion_rows or usb.get("axes",{})
            active_axis=self.ctl.motion_axis
            frame,kind,history=self.ctl.frame,self.ctl.display_kind,list(self.ctl.history)
            events=list(self.ctl.events)
            self.ctl.events.clear()
        if self.network!=self.last_network:
            self.last_network=self.network
            self.hub.config(text="iHub broker  ·  "+self.network)
            self.raman.append("iHub broker  ·  "+self.network)
        if usb and usb is not self.last_usb:
            self.last_usb=usb
            self.show_usb(usb)
        for stamp,state,text in events:
            log=self.laser if state.startswith("LASER_") or state in ("CHECKING","USB_ERROR","DARK","DARK_SAVED") or "laser off" in text.lower() or "SDK readback" in text else self.raman
            level="error" if state in ("ERROR","LASER_FAULT","USB_ERROR","UPLOAD_PENDING","FAILED","LIMIT_ACTIVE") else ""
            log.append(text,level,stamp)
        if frame is not self.last_frame:
            self.last_frame=frame
            if frame is None:
                self.plot.zoom=None
            if self.monitor or kind=="Dark reference":
                if kind=="Dark reference":
                    self.focus.set(False)
                    self.plot.focus_mode=False
                    self.plot.zoom=None
                self.plot.update_frame(frame,kind,history)
        if token:
            if self.ticket.get()!=token[0]:
                self.ticket.set(token[0])
                self.approval_row.pack(before=self.main,fill="x",pady=(0,5))
            seconds=max(0,int(token[1]-time.monotonic()))
            self.expires.config(text=f"Valid for {seconds//60}:{seconds%60:02d}. Use Stop to revoke.")
        elif self.ticket.get():
            self.ticket.set("")
            self.approval_row.pack_forget()
        state=s["state"]
        manual=state in MANUAL_LASER
        self.manual_controls(manual)
        self.stages.refresh(rows,fresh,busy,state,active_axis)
        self.stages.usb_btn.config(text="Verify OFF" if fault else "Check USB")
        for b in self.idle_controls:
            b.state(["disabled" if busy or (fault and b is not self.stages.usb_btn) else "!disabled"])
        if not fresh or active_limits(rows):
            self.ld_btn.state(["disabled"])
        if not fresh or active_limits(rows) or software_limits(rows):
            for b in (self.scan_btn,self.line_btn,self.arm_btn):
                b.state(["disabled"])
        self.axis.config(state="disabled" if busy else "readonly")
        if not busy and self.power_pending_reset:
            self.power.set(Power.LOW.label)
            self.power_pending_reset=False
        self.power.config(state="disabled" if busy or fault else "readonly")
        self.pause_btn.state(["!disabled" if state in ("SCANNING","SIMULATING") else "disabled"])
        self.resume_btn.state(["!disabled" if state in ("PAUSING","PAUSED") else "disabled"])
        self.status.config(text=state.replace("_"," "),style=("Alert.TLabel" if state in (
            "ERROR","LASER_FAULT","LASER_ENABLED","LASER_STOPPING","USB_ERROR","FAILED","UPLOAD_PENDING","LIMIT_ACTIVE") else "TLabel"))
        self.counter.config(text=f"{s['point']} / {s['total']} points" if s["total"] else
                            (f"Axis {active_axis}" if active_axis else ("Busy" if busy else "Idle")))
        self.progress.config(maximum=max(1,s["total"]),value=s["point"])
        self.message.config(text=s["message"].splitlines()[0] if s["message"] else "")
        if self.root.state() in ("normal","zoomed"):
            self.ctl.last_ui_tick=time.monotonic()
        elif manual:
            self.ctl.laser_off()
        self.root.after(120,self.tick)

    def watch_launcher(self,restore,request,blocked):
        if request.wait() and running(STOPPING):
            try:
                if self.root.grab_current() is not None:
                    raise RuntimeError("Close the open dialog before shutting down.")
                self.ctl.reserve_shutdown()
            except (RuntimeError, OSError, tk.TclError, KeyError) as exc:
                blocked.set()
                self.raman.append(f"Shutdown blocked. {exc}")
            else:
                self.external_shutdown=True
                self.shutdown.set()
                self.root.destroy()
                return
        if restore.wait():
            if self.root.state()=="iconic":
                self.root.deiconify()
            (self.root.grab_current() or self.root).lift()
        self.root.after(350,self.watch_launcher,restore,request,blocked)

    def connect(self,online):
        def notify(msg):
            self.network=msg
            online.set(msg=="Connected")
        if self.ctl.laser_fault:
            self.ctl.report(state="LASER_FAULT",message=self.ctl.recovery_notice())
        elif "--wait-for-usb" in sys.argv:
            self.ctl.report(message="No device opened. Verify laser shutdown on site before Check USB.")
        else:
            self.ctl.check()
        self.listener=threading.Thread(target=ihub.serve,args=(self.ctl,self.shutdown,notify),daemon=True)
        self.listener.start()

    def quit(self):
        with self.ctl.lock:
            self.ctl.stop()
            busy=self.ctl.active
            if not busy:
                self.ctl.closing=True
                self.shutdown.set()
        if busy:
            if self.ctl.snapshot()["state"] in MANUAL_LASER:
                # Keep the window responsive and visible until the final readback.
                return
            messagebox.showinfo(TITLE,"A task is still active. Check the instruments and wait for it to finish before closing.")
            return
        self.root.destroy()


def main():
    with unique(STATION) as first, Signal(RESTORE) as restore:
        if running(STOPPING):
            return
        if not first:
            restore.set()
            return
        with Signal(ONLINE,manual=True) as online, Signal(STOP_REQUEST) as request, Signal(STOP_BLOCKED) as blocked:
            root=tk.Tk()
            app=Station(root,Controller())
            root.after(100,app.watch_launcher,restore,request,blocked)
            app.connect(online)
            root.mainloop()
            app.listener.join(timeout=10)
            if app.external_shutdown and not app.listener.is_alive():
                with Signal(STOP_COMPLETE) as complete:
                    complete.set()


if __name__=="__main__":
    main()
