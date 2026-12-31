"""Independent dye presence models for High 300 ms scans."""
import numpy as np
from scipy.ndimage import gaussian_filter1d
import torch
from torch import nn
from raman import ml_v2 as v2, ml_pure_qc as qc
from raman.neural_v2_models import SEResidual

VERSION = "multilabel-v3.0"
NAMES = ("pca_svm", "cnn", "transformer")
LABELS = ("R6G", "MB")
CATEGORIES = ("R6G only", "MB only", "R6G + MB", "DI Water", "Unknown")
# Detector windows specified before testing. The centered profiles are features,
# never the old detector's scores, decisions, file names or reference labels.
CENTERS = (612, 1366, 1404, 1514, 1628, 1654)
OFFSETS = np.arange(-20, 21, 2)
WINDOWS = np.searchsorted(v2.GRID,np.asarray(CENTERS)[:,None]+OFFSETS)
REGION = (v2.GRID >= 1000) & (v2.GRID <= 1800)


def profiles(aligned):
    x = np.asarray(aligned, np.float64)
    if x.ndim != 2 or x.shape[1] != len(v2.GRID) or not np.isfinite(x).all():
        raise ValueError("Invalid aligned rows.")
    delta = np.diff(x[:,REGION],axis=1)
    noise = np.median(abs(delta - np.median(delta, axis=1, keepdims=True)),axis=1)/.95387
    residual = x - gaussian_filter1d(x,10.,axis=1)
    return (residual[:,WINDOWS]/np.maximum(1.,noise[:,None,None])).astype(np.float32)


def transform(x):
    # Compress spikes but preserve weak peaks and their signs.
    return np.arcsinh(np.asarray(x,dtype=np.float32)/3.)


class BandCNN(nn.Module):
    def __init__(self):
        super().__init__()
        self.net = nn.Sequential(nn.Conv1d(6,24,3,padding=1,bias=False),
                                 nn.BatchNorm1d(24), nn.GELU(),
                                 SEResidual(24,24,5), SEResidual(24,32,3),
                                 nn.Flatten(), nn.Linear(32*5,48), nn.GELU(),
                                 nn.Dropout(.15), nn.Linear(48,2))

    def forward(self,x):
        return self.net(x)


class BandTransformer(nn.Module):
    def __init__(self):
        super().__init__()
        self.embed = nn.Linear(21,48)
        self.cls = nn.Parameter(torch.zeros(1,1,48))
        self.pos = nn.Parameter(torch.empty(1,7,48))
        nn.init.trunc_normal_(self.pos,std=.1)
        self.blocks = nn.Sequential(*(nn.TransformerEncoderLayer(
            48,4,144,dropout=.1,activation="gelu",batch_first=True,norm_first=True)
            for _ in range(2)))
        self.head = nn.Sequential(nn.LayerNorm(48),nn.Linear(48,32),nn.GELU(),
                                  nn.Dropout(.1),nn.Linear(32,2))

    def forward(self,x):
        tokens = torch.cat((self.cls.expand(len(x),-1,-1),self.embed(x)),dim=1)
        return self.head(self.blocks(tokens+self.pos)[:,0])


def build(name):
    return {"cnn":BandCNN, "transformer":BandTransformer}[name]()


@torch.inference_mode()
def margins(name,model,x):
    if name == "pca_svm":
        flat = x.reshape(len(x),-1).astype(np.float64)
        pc = (flat-model["mean"]) @ model["components"].T
        scores = pc @ model["coef"].T + model["bias"]
    else:
        model.eval()
        scores = torch.cat([model(chunk) for chunk in torch.from_numpy(x).split(128)]).cpu().numpy()
    if scores.shape != (len(x),2) or not np.isfinite(scores).all():
        raise ValueError("Both dye scores must be finite.")
    return scores


def identify(r6g,mb,water_ok):
    if r6g and mb:
        return CATEGORIES[2]
    if r6g or mb:
        return CATEGORIES[0 if r6g else 1]
    return CATEGORIES[3] if water_ok else CATEGORIES[4]


def blank_pass(obs,gate):
    if tuple(gate["features"]) != qc.FEATURES:
        raise ValueError("Water QC features changed.")
    x = np.asarray(obs,float)
    z = abs((x[:,:4]-np.asarray(gate["center"]))/np.asarray(gate["scale"]))
    return (np.isfinite(x).all(1) & (x[:,6]>=qc.MIN_EDGE_COUNTS) &
            (x[:,5]>1.e-9) & (x[:,0]>1.e-9) & (z.max(1)<=gate["limit"]))

