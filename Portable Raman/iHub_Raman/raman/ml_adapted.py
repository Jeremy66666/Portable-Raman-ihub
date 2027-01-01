"""Two-dye adaptations of Liu et al. and Koyun et al. for offline controls."""
import numpy as np
import torch
from torch import nn

VERSION = "adapted-multilabel-v1"
KEYS = ("pca_svm", "deepcnn", "ramanformer")
ORDER = ("R6G", "MB")
SPLIT_SHA = "799034c0331067ada76de8dafbc5465cc49bc04821eb398d70d1a9ea650bdfe8"


class Liu(nn.Module):
    """Liu, Analyst 2017, Fig. 1. Local ADC length and independent dye logits."""
    def __init__(self):
        super().__init__()
        layers, length, channels = [], 2048, 1
        for out, kernel in ((16, 21), (32, 11), (64, 5)):
            layers.extend([nn.Conv1d(channels, out, kernel),
                           nn.BatchNorm1d(out, eps=.001, momentum=.01),
                           nn.LeakyReLU(.3), nn.MaxPool1d(2, 2)])
            length, channels = (length - kernel + 1) // 2, out
        self.layers = nn.Sequential(*layers, nn.Flatten(), nn.Linear(length * channels, 2048),
                                    nn.BatchNorm1d(2048, eps=.001, momentum=.01), nn.Tanh(),
                                    nn.MaxPool1d(2, 2), nn.Dropout(.5),
                                    nn.Linear(1024, 2), nn.BatchNorm1d(2, eps=.001, momentum=.01))

    def forward(self, x):
        return self.layers(x[:, None, :])


class RamanFormer(nn.Module):
    """Koyun et al. encoder and convolutional readout with two presence logits."""
    def __init__(self):
        super().__init__()
        self.embed = nn.Sequential(nn.Linear(128, 256), nn.ReLU())
        self.enc = nn.Sequential(*(nn.TransformerEncoderLayer(
            256, 8, 1024, activation="gelu", batch_first=True, dropout=0.) for _ in range(3)))
        self.conv = nn.Sequential(nn.Conv1d(256, 256, 9, 2, 4), nn.BatchNorm1d(256), nn.GELU(),
                                  nn.Conv1d(256, 512, 9, 2, 4), nn.BatchNorm1d(512), nn.GELU())
        self.decoder = nn.Sequential(nn.Linear(512, 256), nn.ReLU(), nn.Linear(256, 2))

    def forward(self, x):
        seq = self.enc(self.embed(x.unfold(1, 128, 128)))
        return self.decoder(self.conv(seq.transpose(1, 2)).mean(dim=2))


def build(name):
    return {"deepcnn": Liu, "ramanformer": RamanFormer}[name]()


def inputs(name, x):
    x = np.asarray(x, np.float32)
    width = {"deepcnn": 2048, "ramanformer": 1436}[name]
    if x.ndim != 2 or x.shape[1] != width or not np.isfinite(x).all():
        raise ValueError("Unexpected full-spectrum inputs")
    if name == "deepcnn":
        return x / 65535.
    span = np.ptp(x, axis=1, keepdims=True)
    if np.any(span <= 1.e-12):
        raise ValueError("Flat spectrum")
    return np.pad((x-x.min(axis=1, keepdims=True))/span, ((0, 0), (0, -width % 128)))
