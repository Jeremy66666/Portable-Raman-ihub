"""Windows desktop controller for the portable Raman station."""
import json
import os
import threading
import time
import tkinter as tk
import webbrowser
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from raman import appearance, ihub
from raman.appearance import BASE, INK, MUTED, PAPER
from raman.controller import Controller
from raman.manual import prepare
from raman.motion import SERIALS
from raman.plot import Chart, peaks
from raman.workflow import AXIS, Plan
from raman.desktop import PROJECT, STATION, ONLINE, RESTORE, Signal, unique

TITLE = "Laser + RamanAutofocus Controller"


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
        self.box.tag_configure("error",foreground=PAPER,background=INK)

    def append(self,text,level="",stamp=None):
        b=self.box
        tail=b.yview()[1]>.99
        b.config(state="normal")
        b.insert("end",(stamp or time.strftime("%H:%M:%S"))+"  ","stamp")
        if level:
            b.insert("end",level.upper()+" ",level)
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
        station.button(shortcuts,"Check USB",station.ctl.check)
        self.summary=ttk.Label(shortcuts,width=16,anchor="center")
        self.summary.pack(side="left",padx=(3,0))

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
        if messagebox.askokcancel("Confirm physical motion",command.confirmation(),
                default="cancel",icon="warning",parent=self.station.root):
            ctl.manual(command)

    def refresh(self,rows,fresh,busy,state,active):
        key=(rows,fresh,busy,state,active)
        if self.last and self.last[0] is rows and self.last[1:]==key[1:]:
            return
        self.last=key
        if active:
            hint=f"{state.title()} {active}  ·  Use Stop to request cancellation. Check the actual stage."
        elif busy:
            hint="Stage controls locked while a task or scan approval is active."
        elif not fresh:
            hint="Select Check USB to refresh positions and enable controls."
        else:
            hint="Home one axis at a time. Verify 34,700 counts/mm and set Min and Max before moving."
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
            elif row.get("faults") or not row["enabled"]:
                status="Check axis"
                problems.append(axis)
            elif not row["homed"]:
                status="Not homed"
                unhomed.append(axis)
            else:
                status="Homed"
            labels[0].config(text=status)
            labels[1].config(text=f"{row['counts']:,}" if row else "—")
            labels[2].config(text=f"{row['mm']:.5f}" if row and row["homed"] and
                             not (active==axis and state=="HOMING") else "—")
            for action in ("home","-","+","move"):
                allow=not busy and fresh and row and status in ("Homed","Not homed") and (
                    action=="home" or row["homed"])
                self.buttons[axis,action].state(["!disabled" if allow else "disabled"])
        if active:
            summary=f"{state.title()} {active}"
        elif busy:
            summary="Controls locked"
        elif not fresh or set(rows)!=set(SERIALS):
            summary="Refresh USB"
        elif problems:
            summary="Check "+" ".join(problems)
        elif unhomed:
            summary="Not homed: "+" ".join(unhomed)
        else:
            summary="All axes homed"
        self.summary.config(text=summary)


class Station:
    def __init__(self,root,ctl):
        self.root,self.ctl=root,ctl
        self.shutdown=threading.Event()
        self.network="Connecting"
        self.last_network=None
        self.last_usb=None
        self.last_frame=None
        self.monitor=True
        self.focus=tk.BooleanVar(value=False)
        self.ticket=tk.StringVar()
        self.idle_controls=[]
        self.values={a+side:"" for a in "XYZ" for side in ("lo","hi")}
        self.values.update(nx="1",ny="1",dx="0.05",dy="0.05",radius="0.08",clearance="")
        root.title(TITLE)
        sw,sh=root.winfo_screenwidth(),root.winfo_screenheight()
        width,height=min(1920,sw-44),min(890,sh-96)
        root.geometry(f"{width}x{height}+{max(0,(sw-width)//2)}+{max(0,(sh-height)//3)}")
        root.minsize(900,590)
        root.protocol("WM_DELETE_WINDOW",self.quit)
        appearance.configure(root)
        body=ttk.Frame(root,padding=(10,9,10,5))
        body.pack(fill="both",expand=True)
        self.bar=Toolbar(body)
        self.bar.pack(fill="x")
        self.stages=StagePanel(body,self)
        g=self.bar.group()
        self.stop_btn=self.button(g,"Stop",ctl.stop,False,"Stop.TButton")
        self.pause_btn=self.button(g,"Pause",ctl.pause,False)
        self.resume_btn=self.button(g,"Resume",self.resume,False)
        g=self.bar.group()
        ttk.Label(g,text="Power:").pack(side="left",padx=(0,5))
        power=ttk.Combobox(g,state="readonly",values=("Low",),width=6,font=BASE)
        power.current(0)
        power.pack(side="left",padx=(0,5))
        ttk.Label(g,text="Laser: Auto").pack(side="left",padx=3)
        self.button(self.bar.group(),"Start Z scan then 2D scan",lambda:self.launch(None))
        g=self.bar.group()
        self.axis=ttk.Combobox(g,state="readonly",values=("Y axis","X axis"),width=7,font=BASE)
        self.axis.current(0)
        self.axis.pack(side="left",padx=(0,4))
        self.button(g,"1D Scan",lambda:self.launch(self.axis.get()[0]))
        self.tools=Toolbar(body)
        self.tools.pack(fill="x",pady=(2,3))
        g=self.tools.group()
        self.monitor_btn=self.button(g,"Monitor: ON",self.toggle_monitor,False)
        self.button(g,"Draw Once",self.draw_once,False)
        self.button(g,"Capture Dark",self.capture_dark)
        self.button(self.tools.group(),"Analyze Latest",self.analyze,False)
        g=self.tools.group()
        self.button(g,"Scan Setup...",self.setup)
        self.button(g,"Simulate 2x2",ctl.simulate)
        g=self.tools.group()
        self.button(g,"Arm iHub",self.arm_options)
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
        self.status=ttk.Label(footer,width=22)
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
        self.laser.append("Low power · 100 ms integration · 200 ms cycle.")
        self.laser.append("Automatic laser control. OFF is checked after each light frame.")
        self.raman.append("Station ready. Use Scan Setup to review travel limits and the focus range.")
        self.raman.append("Globus destination  /pcl_photonics/raman_workflows/")
        self.tick()

    def button(self,group,title,fn,idle=True,style="TButton"):
        b=ttk.Button(group,text=title,style=style,command=lambda:self.safe(fn))
        b.pack(side="left",padx=(0,3))
        if idle:
            self.idle_controls.append(b)
        return b

    def safe(self,fn):
        try:
            fn()
        except Exception as exc:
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
        ttk.Label(group,text="Verify the stage scale of 34,700 counts/mm and all clearances on site.").grid(columnspan=5,sticky="w",padx=7,pady=(6,1))
        group=ttk.LabelFrame(panel,text="Scan grid and Z autofocus",padding=10)
        group.pack(fill="x",pady=9)
        for i,(name,key) in enumerate([("X points","nx"),("Y points","ny"),("DX (mm)","dx"),("DY (mm)","dy"),
                                      ("Z radius (mm)","radius"),("Clearance Z (mm)","clearance")]):
            j=2*(i%2)
            ttk.Label(group,text=name,width=17).grid(row=i//2,column=j,sticky="w",padx=7)
            ttk.Entry(group,width=11,textvariable=values[key]).grid(row=i//2,column=j+1,padx=7,pady=5)
        ttk.Label(group,text="The current position is the first XY point and Z search center.\n"
                  "Clearance Z is an absolute retraction position for lateral travel.\n"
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
            self.values=config
            self.stages.sync_limits()
            self.raman.append(f"Setup saved for this session. Grid {config['nx']} × {config['ny']}, Z ±{config['radius']} mm.")
            win.destroy()
        ttk.Button(panel,text="Cancel",command=win.destroy).pack(side="right")
        ttk.Button(panel,text="Apply",command=apply).pack(side="right",padx=6)
        ttk.Label(panel,text="Apply saves settings only. No motion.").pack(side="left")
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
        z=plan.origin["Z"]
        xs,ys=zip(*plan.grid())
        mode=f"Line scan on {axis}" if axis else "2D scan"
        warning="Authorize one iHub run within five minutes" if remote else "Start a live scan immediately"
        if messagebox.askokcancel("Confirm motion and laser exposure",
            f"{warning}?\n\n{mode}   ·   {plan.nx} × {plan.ny} points\n"
            f"X  {min(xs):.5f} to {max(xs):.5f} mm\nY  {min(ys):.5f} to {max(ys):.5f} mm\n"
            f"Z  {z-plan.radius:.5f} to {z+plan.radius:.5f} mm\nClearance Z  {plan.clearance:g} mm\n"
            "11 low-power exposures per point, 100 ms integration each.\n"
            "Completed data will transfer to /pcl_photonics/raman_workflows/.\n\n"
            "I have verified the axes, 34,700 counts/mm scale, entire travel path, "
            "laser enclosure, interlocks and emergency stop. I will stay at the instrument.",
            parent=self.root,default="cancel",icon="warning"):
            code=self.ctl.approve(plan)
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
            if sensor["laser_enabled"] is False:
                self.laser.append("Laser OFF confirmed at USB check.")
        for a,r in usb.get("axes",{}).items():
            position=f"{r['mm']:.5f} mm" if r["homed"] else "Not homed"
            self.raman.append(f"{a}  {r['model']}  {r['serial']}  ·  {position}")
            for issue in r["issues"]:
                if issue!="Read-only mode. Set software travel limits for all three axes." and "homed" not in issue.lower():
                    self.raman.append(f"{a}  {issue}","error")
        if any(not row["controller_limits_set"] for row in usb.get("axes",{}).values()):
            self.raman.append("Travel limits unavailable. Verify the stage scale and enter safe limits in Scan Setup.","warning")
        if not usb.get("globus",{}).get("ok",True):
            self.raman.append(usb["globus"]["message"],"warning")

    def tick(self):
        with self.ctl.lock:
            s=self.ctl.snapshot()
            busy=self.ctl.active or self.ctl.approval is not None
            usb,token=self.ctl.usb,self.ctl.approval
            fresh=bool(usb.get("usb_ok") and self.ctl.last_probe and time.monotonic()-self.ctl.last_probe<=300)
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
            log=self.laser if state in ("CHECKING","USB_ERROR","DARK","DARK_SAVED") or "Laser OFF" in text else self.raman
            level="error" if state in ("ERROR","USB_ERROR","UPLOAD_PENDING","FAILED") else ""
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
        self.stages.refresh(rows,fresh,busy,state,active_axis)
        for b in self.idle_controls:
            b.state(["disabled" if busy else "!disabled"])
        self.axis.config(state="disabled" if busy else "readonly")
        self.pause_btn.state(["!disabled" if state in ("SCANNING","SIMULATING") else "disabled"])
        self.resume_btn.state(["!disabled" if state in ("PAUSING","PAUSED") else "disabled"])
        self.status.config(text=state.replace("_"," "),style=("Alert.TLabel" if state in (
            "ERROR","USB_ERROR","FAILED","UPLOAD_PENDING") else "TLabel"))
        self.counter.config(text=f"{s['point']} / {s['total']} points" if s["total"] else
                            (f"Axis {active_axis}" if active_axis else ("Busy" if busy else "Idle")))
        self.progress.config(maximum=max(1,s["total"]),value=s["point"])
        self.message.config(text=s["message"].splitlines()[0] if s["message"] else "")
        self.root.after(120,self.tick)

    def watch_launcher(self,restore):
        if restore.wait():
            if self.root.state()=="iconic":
                self.root.deiconify()
            (self.root.grab_current() or self.root).lift()
        self.root.after(350,self.watch_launcher,restore)

    def connect(self,online):
        def notify(msg):
            self.network=msg
            online.set(msg=="Connected")
        self.ctl.check()
        self.listener=threading.Thread(target=ihub.serve,args=(self.ctl,self.shutdown,notify),daemon=True)
        self.listener.start()

    def quit(self):
        with self.ctl.lock:
            self.ctl.stop()
            busy=self.ctl.active
            if not busy:
                self.shutdown.set()
        if busy:
            messagebox.showinfo(TITLE,"A task is still active. Check the instruments and wait for it to finish before closing.")
            return
        self.root.destroy()


def main():
    with unique(STATION) as first, Signal(RESTORE) as restore:
        if not first:
            restore.set()
            return
        with Signal(ONLINE,manual=True) as online:
            root=tk.Tk()
            app=Station(root,Controller())
            app.watch_launcher(restore)
            app.connect(online)
            root.mainloop()
            app.listener.join(timeout=10)


if __name__=="__main__":
    main()
