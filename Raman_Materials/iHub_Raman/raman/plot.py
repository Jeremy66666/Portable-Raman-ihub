"""A Qt Charts style spectrum view, with native Tk mouse bindings."""
import bisect
import math
import tkinter as tk

from .appearance import BASE, CHART_TITLE, LARGE, SMALL
from .workflow import AXIS


SPECTRUM_BLUE = "#2097d4"


def nice_scale(lo, hi, count):
    width = max(hi-lo, 1e-6)
    base = 10**math.floor(math.log10(width/count))
    step = next(k*base for k in (1,2,2.5,5,10) if k*base >= width/count)
    return math.floor(lo/step)*step, math.ceil(hi/step)*step, step


def peaks(counts):
    """Return well separated local maxima of a median-filtered raw trace."""
    smooth = [sorted(counts[i-1:i+2])[1] for i in range(1,len(counts)-1)]
    candidates = []
    for i in range(12,len(smooth)-12):
        value = smooth[i]
        if 250 <= AXIS[i+1] <= 2400 and value >= smooth[i-1] and value > smooth[i+1]:
            contrast = value - max(min(smooth[i-12:i]), min(smooth[i+1:i+13]))
            if contrast > 0:
                candidates.append((contrast,i+1))
    selected = []
    for contrast,i in sorted(candidates,reverse=True):
        if all(abs(AXIS[i]-AXIS[j])>25 for j,_ in selected):
            selected.append((i,contrast))
            if len(selected)==3:
                break
    return selected


class Chart(tk.Canvas):
    def __init__(self, owner):
        super().__init__(owner,bg="white",width=700,height=500,highlightthickness=0,cursor="crosshair")
        self.frame = None
        self.kind = ""
        self.curve = []
        self.focus_mode = False
        self.zoom = None
        self.markers = []
        self.box = None
        self.series = []
        self.bind("<Configure>",self.render)
        self.bind("<Motion>",self.probe)
        self.bind("<Leave>",lambda e:self.delete("cursor"))
        self.bind("<MouseWheel>",self.wheel)
        self.bind("<Double-Button-1>",self.reset)
        self.bind("<Button-3>",self.reset)

    def reset(self,event=None):
        self.zoom = None
        self.render()

    def update_frame(self,frame,kind,history):
        self.frame,self.kind,self.curve=frame,kind,list(history)
        self.markers=[]
        self.render()

    def switch(self,focus):
        self.focus_mode=focus
        self.reset()

    def wheel(self,event):
        if not self.box or not self.series:
            return
        x0,y0,x1,y1,lo,hi,_,_=self.box
        if not (x0<=event.x<=x1 and y0<=event.y<=y1):
            return
        start,end=self.extent
        t=(event.x-x0)/(x1-x0)
        width=min(end-start,max((end-start)/128,(hi-lo)*(.72 if event.delta>0 else 1/.72)))
        left=max(start,min(end-width,lo+t*(hi-lo-width)))
        self.zoom=(left,left+width)
        self.render()

    def probe(self,event):
        self.delete("cursor")
        if not self.series or not self.box:
            return
        x0,y0,x1,y1,lo,hi,floor,ceil=self.box
        if not (x0 <= event.x <= x1 and y0 <= event.y <= y1):
            return
        x=lo+(hi-lo)*(event.x-x0)/(x1-x0)
        idx=bisect.bisect_left(self.series,(x,))
        pair=min(self.series[max(0,idx-1):idx+1],key=lambda item:abs(x-item[0]))
        sx,sy=pair
        px=x0+(sx-lo)*(x1-x0)/(hi-lo)
        py=y1-(sy-floor)*(y1-y0)/(ceil-floor)
        unit="mm" if self.focus_mode else "cm⁻¹"
        text=f"{sx:.5f} {unit}   {sy:.1f}" if self.focus_mode else f"{sx:.2f} {unit}   {sy:,} counts"
        self.create_line(px,y0,px,y1,dash=(3,4),fill="#707070",tags="cursor")
        self.create_oval(px-4,py-4,px+4,py+4,fill="black",outline="white",tags="cursor")
        xlab=px+12 if px < x1-200 else px-12
        tag=self.create_text(xlab,max(y0+14,py-20),anchor="w" if xlab>px else "e",text=text,
                             font=BASE,fill="black",tags="cursor")
        a,b,c,d=self.bbox(tag)
        rect=self.create_rectangle(a-5,b-3,c+5,d+3,fill="white",outline="#808080",tags="cursor")
        self.tag_lower(rect,tag)

    def render(self,event=None):
        self.delete("all")
        self.box=None
        w,h=self.winfo_width(),self.winfo_height()
        if w<230 or h<180:
            return
        left,top,right,bottom=86,66,w-38,h-68
        focus=self.focus_mode
        title="Autofocus curve" if focus else "Raman Spectrum (real-time)"
        if self.frame:
            if self.kind != "Acquisition" or focus:
                title=("Autofocus curve" if focus else "Raman Spectrum")+"  —  "+self.kind
            if self.frame.get("focus_mode")=="silicon":
                title+="   ·   Si 520.7"
            if self.frame.get("xy_index"):
                title+=f"   ·   XY {self.frame['xy_index']}   ·   {self.frame['phase'].capitalize()}"
        simulated=self.frame and (self.frame.get("simulated") is True or "simulation" in self.kind.lower())
        self.create_text(w/2,21 if simulated else 30,text=title,font=CHART_TITLE,fill="black")
        if simulated:
            note="SIMULATION   ·   No sample measured"
            if not focus and w>=520:
                if self.frame.get("focus_mode")=="silicon":
                    note="SIMULATION   ·   Synthetic Si and interference   ·   No sample measured"
                elif self.frame.get("focus_mode","broadband")=="broadband":
                    note="SIMULATION   ·   Test peaks at 1002 and 1580 cm⁻¹   ·   No sample measured"
            self.create_text(w/2,45,text=note,font=BASE,fill="black")
        self.create_text((left+right)/2,h-21,text="Z position (mm)" if focus else "Raman shift (cm⁻¹)",
                         font=LARGE,fill="black")
        self.create_text(19,(top+bottom)/2,text="Peak contrast" if focus else "Intensity",
                         angle=90,font=LARGE,fill="black")
        if focus:
            points=sorted(self.curve)
            self.extent=(points[0][0],points[-1][0]) if len(points)>1 and points[-1][0]>points[0][0] else (0.,1.)
            if points and self.extent==(0.,1.) and len(points)==1:
                self.extent=(points[0][0]-.005,points[0][0]+.005)
        else:
            points=list(zip(AXIS,self.frame["counts"])) if self.frame else []
            self.extent=(0.,3300.)
        if self.zoom and (self.zoom[1]<=self.extent[0] or self.zoom[0]>=self.extent[1]):
            self.zoom=None
        lo,hi=self.zoom or self.extent
        self.series=[p for p in points if lo<=p[0]<=hi]
        def X(x):
            return left+(x-lo)*(right-left)/(hi-lo)
        if self.series:
            values=[p[1] for p in self.series]
            a,b=min(values),max(values)
            pad=max(1.,(b-a)*.06)
            floor,ceil,step=nice_scale(max(0,a-pad),b+pad,max(4,min(9,int((bottom-top)/48))))
        else:
            floor,ceil,step=0,1000,200
        def Y(value):
            return bottom-(value-floor)*(bottom-top)/(ceil-floor)
        self.box=left,top,right,bottom,lo,hi,floor,ceil
        grid="#dcdcdc"
        for i in range(round((ceil-floor)/step)+1):
            value=floor+i*step
            py=Y(value)
            self.create_line(left,py,right,py,fill=grid)
            self.create_text(left-10,py,text=f"{value:.1f}" if step<1 else f"{value:.0f}",
                             anchor="e",font=BASE,fill="black")
        n=6 if right-left>=490 else 4
        if not focus and not self.zoom:
            n=11 if right-left>=825 else 6
        for i in range(n+1):
            x=lo+(hi-lo)*i/n
            px=X(x)
            self.create_line(px,top,px,bottom,fill=grid)
            tick=f"{x:.4f}" if focus else (f"{x:.1f}" if self.zoom else f"{x:.0f}")
            self.create_text(px,bottom+19,text=tick,font=BASE,fill="black")
        self.create_line(left,top,left,bottom,right,bottom,fill="#808080")
        if not self.series:
            msg="No focus samples in this view" if focus else ("No samples in this range" if points else "Waiting for a spectrum")
            self.create_text((left+right)/2,(top+bottom)/2,text=msg,fill="#606060",font=BASE)
            return
        trace=[(X(x),Y(y)) for x,y in self.series]
        if len(trace)>=2:
            color="black" if focus or self.frame.get("phase")=="dark" else SPECTRUM_BLUE
            self.create_line(*[v for p in trace for v in p],width=2,fill=color,joinstyle="round")
        if focus or len(trace)<20:
            for px,py in trace:
                self.create_oval(px-4,py-4,px+4,py+4,fill="black",outline="white")
        if not focus:
            for i,_ in self.markers:
                if lo<=AXIS[i]<=hi:
                    x,y=X(AXIS[i]),Y(self.frame["counts"][i])
                    self.create_oval(x-4,y-4,x+4,y+4,fill="black",outline="white")
                    self.create_text(x,y-13,text=f"{AXIS[i]:.1f}",fill="black",font=SMALL)
