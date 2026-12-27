"""Portable Raman V2.1. CPU-sized SE residual CNN and 1D vision transformer."""
import numpy as np
import torch
from torch import nn
from torch.nn import functional as F

from .ml_v2 import GRID, TARGETS


def normalize(x, method, scaler):
    """Both transforms act on calibrated spectra. The frozen scaler uses training rows only."""
    a = np.asarray(x, dtype=np.float32)
    if a.ndim != 2 or a.shape[1] != len(GRID) or not np.isfinite(a).all():
        raise ValueError("Expected finite, aligned V2 spectra")
    if method == "standard":
        return scaler.transform(a)
    if method != "minmax":
        raise ValueError("Unknown normalization")
    span = np.ptp(a, axis=1, keepdims=True)
    if np.any(span <= 1e-12):
        raise ValueError("Flat aligned spectrum")
    return (a - a.min(axis=1, keepdims=True)) / span


class SEResidual(nn.Module):
    def __init__(self, cin, cout, kernel):
        super().__init__()
        self.body = nn.Sequential(
            nn.Conv1d(cin, cout, kernel, padding=kernel // 2, bias=False),
            nn.BatchNorm1d(cout), nn.GELU(),
            nn.Conv1d(cout, cout, kernel, padding=kernel // 2, bias=False),
            nn.BatchNorm1d(cout))
        self.se = nn.Sequential(nn.AdaptiveAvgPool1d(1), nn.Flatten(),
                                nn.Linear(cout, cout // 4), nn.ReLU(),
                                nn.Linear(cout // 4, cout), nn.Sigmoid())
        self.skip = nn.Identity() if cin == cout else nn.Sequential(
            nn.Conv1d(cin, cout, 1, bias=False), nn.BatchNorm1d(cout))

    def forward(self, x):
        y = self.body(x)
        return F.max_pool1d(F.gelu(self.skip(x) + y * self.se(y).unsqueeze(-1)), 2)


class RamanNetV2(nn.Module):
    def __init__(self):
        super().__init__()
        self.layers = nn.Sequential(
            nn.Conv1d(1, 16, 7, stride=2, padding=3, bias=False),
            nn.BatchNorm1d(16), nn.GELU(),
            SEResidual(16, 16, 7), SEResidual(16, 32, 5), SEResidual(32, 64, 3),
            # Retain coarse band location instead of averaging over the entire spectrum.
            nn.AdaptiveAvgPool1d(16), nn.Flatten(), nn.Linear(64 * 16, 96),
            nn.GELU(), nn.Dropout(0.15), nn.Linear(96, len(TARGETS)))

    def forward(self, x):
        return self.layers(x.unsqueeze(1))


class RamanViTV2(nn.Module):
    def __init__(self):
        super().__init__()
        self.width = 48
        self.pad = -len(GRID) % self.width
        count = (len(GRID) + self.pad) // self.width
        dim = 96
        self.embed = nn.Linear(self.width, dim)
        self.cls = nn.Parameter(torch.zeros(1, 1, dim))
        self.position = nn.Parameter(torch.empty(1, count + 1, dim))
        nn.init.trunc_normal_(self.position, std=0.05)
        nn.init.trunc_normal_(self.cls, std=0.02)
        self.blocks = nn.Sequential(*[
            nn.TransformerEncoderLayer(dim, 4, dim * 3, dropout=0.1, activation="gelu",
                                       batch_first=True, norm_first=True) for _ in range(4)])
        self.head = nn.Sequential(nn.LayerNorm(dim), nn.Linear(dim, 64), nn.GELU(),
                                  nn.Dropout(0.1), nn.Linear(64, len(TARGETS)))

    def forward(self, x):
        # Four trailing zeros complete the last patch. No measured bands are dropped.
        patches = F.pad(x, (0, self.pad)).reshape(len(x), -1, self.width)
        tokens = torch.cat((self.cls.expand(len(x), -1, -1), self.embed(patches)), dim=1)
        return self.head(self.blocks(tokens + self.position)[:, 0])


def build(name):
    return {"cnn_v2": RamanNetV2, "transformer_v2": RamanViTV2}[name]()
