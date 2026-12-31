"""Liu et al. Figure 1, raw spectrum arm, output dimension set by local class count."""
import numpy as np
import torch
from torch import nn


def raw_input(points):
    x = np.asarray(points, dtype=np.float32)
    if (x.ndim != 2 or x.shape[1] != 2048 or not np.isfinite(x).all()
            or x.min() < 0 or x.max() >= 65535):
        raise ValueError("Expected unclipped 2048-pixel spectra.")
    return x / 65535.


class Liu(nn.Module):
    def __init__(self):
        super().__init__()
        ops, width, chan = [], 2048, 1
        for out, k in [(16,21),(32,11),(64,5)]:
            ops.extend([nn.Conv1d(chan,out,k),nn.BatchNorm1d(out,eps=.001,momentum=.01),
                        nn.LeakyReLU(.3),nn.MaxPool1d(2,2)])
            width, chan = (width-k+1)//2, out
        self.layers = nn.Sequential(*ops, nn.Flatten(), nn.Linear(width*chan,2048),
                                    nn.BatchNorm1d(2048,eps=.001,momentum=.01), nn.Tanh(),
                                    nn.MaxPool1d(2,2), nn.Dropout(.5),
                                    nn.Linear(1024,3), nn.BatchNorm1d(3,eps=.001,momentum=.01))

    def forward(self,x):
        # CrossEntropyLoss applies log-softmax. Pool dense features within each row.
        return self.layers(x)

