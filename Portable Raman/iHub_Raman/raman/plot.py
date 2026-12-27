"""A Qt Charts style spectrum view, with native Tk mouse bindings."""
import bisect
import math
import tkinter as tk

from .appearance import BASE, CHART_TITLE, LARGE, SMALL
from .workflow import AXIS, XY_CLIP_WARNING_LIMIT
from .motion import COUNTS_PER_MM
from .spectrum_data import display_values


SPECTRUM_BLUE = "#2097d4"


def nice_scale(lo, hi, count):
    width = max(hi-lo, 1e-6)
    base = 10**math.floor(math.log10(width/count))
    step = next(k*base for k in (1,2,2.5,5,10) if k*base >= width/count)
    return math.floor(lo/step)*step, math.ceil(hi/step)*step, step


def peaks(counts, axis=AXIS, limits=(250,2400)):
    """Return separated local maxima of the displayed trace."""
    smooth = [sorted(counts[i-1:i+2])[1] for i in range(1,len(counts)-1)]
    candidates = []
    for i in range(12,len(smooth)-12):
        value = smooth[i]
        if limits[0] <= axis[i+1] <= limits[1] and value >= smooth[i-1] and value > smooth[i+1]:
            contrast = value - max(min(smooth[i-12:i]), min(smooth[i+1:i+13]))
            if contrast > 0:
                candidates.append((contrast,i+1))
    selected = []
    for contrast,i in sorted(candidates,reverse=True):
        if all(abs(axis[i]-axis[j])>25 for j,_ in selected):
            selected.append((i,contrast))
            if len(selected)==3:
                break
    return selected


class Chart(tk.Canvas):
    def __init__(self, owner):
        super().__init__(owner,bg="white",width=700,height=500,highlightthickness=0,cursor="crosshair")
        self.frame = None
        self.axis = AXIS
        self.values = []
        self.signal = ""
        self.fit = None
        self.subtract = True
        self.full_range = False
        self.extent = (200.,2500.)
        self.kind = ""
        self.curve = []
        self.live_scale = None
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
        self.axis=frame.get("shift_cm_1",AXIS) if frame else AXIS
        self.refresh_signal()

    def refresh_signal(self):
        self.values,self.signal=display_values(self.frame,self.subtract) if self.frame else ([],"")
        self.fit=None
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
        text=f"{sx:.5f} {unit}   Score {sy:.2f}" if self.focus_mode else f"{sx:.2f} {unit}   {sy:,.1f} counts"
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
            if self.frame.get("xy_index"):
                title+=f"   ·   XY {self.frame['xy_index']}   ·   {self.frame['phase'].capitalize()}"
                warning = self.frame.get("saturation_warning")
                if warning is None:  # Saved XY points from before the warning threshold.
                    pixels = self.frame.get("saturated_pixels")
                    warning = len(pixels) > XY_CLIP_WARNING_LIMIT if isinstance(pixels, list) else self.frame.get("saturated")
                if warning:
                    title += "   ·   SATURATED"
            if not focus:
                title += "   ·   " + self.signal
        simulated=self.frame and (self.frame.get("simulated") is True or "simulation" in self.kind.lower())
        manual_xyz = self.frame and self.frame.get("manual_xyz") and self.frame.get("xyz_readback_counts") and not focus
        self.create_text(w/2,20 if simulated or manual_xyz else 30,text=title,font=CHART_TITLE,fill="black")
        if simulated:
            note="SIMULATION   ·   No sample measured"
            self.create_text(w/2,45,text=note,font=BASE,fill="black")
        self.create_text((left+right)/2,h-21,text="Z position (mm)" if focus else "Raman shift (cm⁻¹)",
                         font=LARGE,fill="black")
        self.create_text(19,(top+bottom)/2,text="Focus score" if focus else "Intensity",
                         angle=90,font=LARGE,fill="black")
        if focus:
            points=sorted(self.curve)
            self.extent=(points[0][0],points[-1][0]) if len(points)>1 and points[-1][0]>points[0][0] else (0.,1.)
            if points and self.extent==(0.,1.) and len(points)==1:
                self.extent=(points[0][0]-.005,points[0][0]+.005)
        else:
            points=list(zip(self.axis,self.values))
            self.extent=(self.axis[0],self.axis[-1]) if self.full_range else (200.,2500.)
        if self.zoom and (self.zoom[1]<=self.extent[0] or self.zoom[0]>=self.extent[1]):
            self.zoom=None
        lo,hi=self.zoom or self.extent
        self.series=[p for p in points if lo<=p[0]<=hi]
        def X(x):
            return left+(x-lo)*(right-left)/(hi-lo)
        if focus:
            floor,ceil,step=0,100,20
        elif self.series:
            values=[p[1] for p in self.series]
            if self.fit:
                values.extend(v for x,v in self.fit["fitted"] if lo<=x<=hi)
            a,b=min(values),max(values)
            if manual_xyz:
                # Let the axis grow to include new peaks, but do not scale
                # every falling peak back to the top of the plot.
                key=(self.frame.get("session_id"),lo,hi)
                if self.live_scale and self.live_scale[0]==key:
                    a,b=min(a,self.live_scale[1]),max(b,self.live_scale[2])
                self.live_scale=(key,a,b)
                axes=self.frame["xyz_readback_counts"]
                note="    ".join(f"{a} {axes[a]['end']/COUNTS_PER_MM:.5f}" for a in "XYZ")+" mm"
                centers=peaks(self.values,self.axis,(lo,hi))
                if centers:
                    index,contrast=centers[0]
                    note+=f"    ·    Peak {self.axis[index]:.1f} cm⁻¹    ·    Contrast {contrast:,.0f} counts"
                self.create_text(w/2,44,text=note,font=SMALL,fill="black")
            else:
                self.live_scale=None
            pad=max(1.,(b-a)*.06)
            floor,ceil,step=nice_scale(a-pad if a<0 else max(0,a-pad),b+pad,max(4,min(9,int((bottom-top)/48))))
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
        if not focus and not self.zoom:
            interval=200 if right-left>=900 else (500 if right-left>=490 else 1000)
            ticks=[lo]
            for x in range(math.ceil(lo/interval)*interval,math.ceil(hi),interval):
                if min(x-lo,hi-x)*(right-left)/(hi-lo)>=48:
                    ticks.append(x)
            ticks.append(hi)
        else:
            n=6 if right-left>=490 else 4
            ticks=[lo+(hi-lo)*i/n for i in range(n+1)]
        for x in ticks:
            px=X(x)
            self.create_line(px,top,px,bottom,fill=grid)
            tick=f"{x:.4f}" if focus else (f"{x:.1f}" if self.zoom or (self.full_range and x in (lo,hi)) else f"{x:.0f}")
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
            if self.fit:
                fitline=[(X(x),Y(y)) for x,y in self.fit["fitted"] if lo<=x<=hi]
                if len(fitline)>1:
                    self.create_line(*[v for p in fitline for v in p],fill="black",width=2,dash=(5,3))
                c=self.fit["center"]
                if lo<=c<=hi:
                    self.create_line(X(c),top,X(c),bottom,fill="#555555",dash=(2,4))
                    self.create_text(X(c),top-11,text=f"{self.fit['method']}  {c:.2f} cm⁻¹",font=SMALL)
            for i,_ in self.markers:
                if lo<=self.axis[i]<=hi:
                    x,y=X(self.axis[i]),Y(self.values[i])
                    self.create_oval(x-4,y-4,x+4,y+4,fill="black",outline="white")
                    self.create_text(x,y-13,text=f"{self.axis[i]:.1f}",fill="black",font=SMALL)
