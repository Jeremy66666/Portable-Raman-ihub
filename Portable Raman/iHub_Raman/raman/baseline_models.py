"""CPU literature controls. Independent of the iHub, instrument and transfer APIs."""
import numpy as np
from . import ml_v2 as v2

REVISION = "56b715e0dddcd3ef356777e3e539c14a19a7a0ca"
NAMES = ("baseline_pca_svm", "baseline_cnn", "baseline_ramanformer")
FILES = dict(zip(NAMES, ["pca_svm.joblib", "deepcnn.pt", "ramanformer.pt"]))
PATCH = 128


def no_peaks(x):
    # Same scaling and model selection protocol as V2. No handcrafted or reference features.
    return np.empty((len(x), 0), dtype=x.dtype)


def network(name):
    if name == "baseline_cnn":
        from .benchmark_raman.DeepCNN import DeepCNN
        return DeepCNN(sp_size=len(v2.GRID), num_classes=3)
    if name == "baseline_ramanformer":
        from .benchmark_raman.RamanFormer import RamanFormer
        padded = len(v2.GRID) + (-len(v2.GRID) % PATCH)
        return RamanFormer(sp_size=padded, patch_size=PATCH, num_classes=3)
    raise ValueError("Unknown neural model")


def inputs(name, x, mean, scale):
    import torch
    normalized = (x - mean) / scale
    if name == "baseline_ramanformer":
        # Fill the last patch with training-mean intensities in normalized units.
        normalized = np.pad(normalized, ((0, 0), (0, -x.shape[1] % PATCH)))
    return torch.from_numpy(np.ascontiguousarray(normalized, dtype=np.float32)).unsqueeze(1)


def neural_scores(net, data):
    import torch
    net.eval()
    with torch.inference_mode():
        return torch.cat([net(batch).sigmoid() for batch in data.split(128)]).numpy()


def predict(name, stream, x):
    if name == "baseline_pca_svm":
        import joblib
        model = joblib.load(stream)
        return v2.score(x, model, no_peaks)[0]
    import torch
    torch.set_num_threads(4)
    state = torch.load(stream, map_location="cpu", weights_only=True)
    net = network(name)
    net.load_state_dict(state["model"], strict=True)
    return neural_scores(net, inputs(name, x, state["mean"].numpy(), state["scale"].numpy()))
