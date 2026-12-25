"""CPU inference worker for the 2026-09-21 pointwise Raman mixture models.

Run in the Machine_Learning environment. Input is a JSON list of dark-subtracted
detector frames. Output preserves input order. Scores are independent probabilities
for R6G, methylene blue and adenine, excluding the water background channel.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path
import sys

for variable in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS"):
    os.environ[variable] = "1"

import numpy as np


MODELS = Path(__file__).resolve().parents[2] / "Machine_Learning" / "models"
# File_Index.csv in Portable_Raman_Reference_Data. The archive deduplicates
# SVM4 v7's identical mixture weights into _PCA_SVM_v5_dual_minmax_raw.
SHA256 = {
    "pca_svm": {
        "meta.json": "A142172B6A2EB668CDF823531F361EADD773C92F7B0EF7B391A5BCA9798081F5",
        "mix_scaler_raw.joblib": "61D0A197130D3B01D8E6AC0150334D4B486CD08E64F271E170C3ED279C3A89DA",
        "mix_pca_raw.joblib": "39A6DF4D2287160F106872ED0C9AE0DABCA34481D69A452DAC247377A5E1DA20",
        "ovr_scaler_raw.joblib": "0FE9F1D6BDE48901F6B856D1A36DD85FB8F6701733F04E4EE56C3500F6DBC67A",
        "ovr_svms_raw.joblib": "60EEE94216B9B34FAA96EC4D1780B89439D0E47BF09E7646AC7AA756AE25FBF2",
    },
    "cnn": {"cnn_mixture.pt": "854288EE029E07B987F7609590654DAC3FC0825320696A91DFB38ED566E26EAF"},
    "transformer": {"vit1d_mixture.pt": "F37E5E5F98FAD41BF174E66B81673937231611072FA68C5B3433054ABB104671"},
}


def verified_files(model):
    # Deserialize only the bytes we actually verified, including for joblib.
    files = {}
    for name, expected in SHA256[model].items():
        data = (MODELS / model / name).read_bytes()
        if hashlib.sha256(data).hexdigest().upper() != expected:
            raise ValueError(f"Incorrect model file or checksum mismatch for {model}/{name}")
        files[name] = io.BytesIO(data)
    return files


def preprocess(frame):
    if (not isinstance(frame, list) or len(frame) != 2048
            or not all(type(value) in (int, float) for value in frame)):
        return None, "expected 2048 detector values"
    values = np.asarray(frame, dtype=np.float64)
    if not np.isfinite(values).all() or np.abs(values).max() > 65535:
        return None, "invalid dark-subtracted detector values"
    # All three legacy scripts subtract dark once and drop the first 90 pixels.
    signal = values[90:]
    if np.ptp(signal) < 100 or signal.std() < 15:
        return None, "low signal"
    windows = np.lib.stride_tricks.sliding_window_view(np.pad(signal, 7, mode="edge"), 15)
    baseline = np.convolve(np.pad(windows.min(axis=1), 7, mode="edge"), np.ones(15) / 15, mode="valid")
    corrected = signal - baseline
    if np.ptp(corrected) < 1e-12:
        return None, "flat baseline-corrected spectrum"
    return corrected, ""


def peak_features(raw):
    # SVM4 was trained with this fixed linear mapping, independent of plot calibration.
    signal = raw.astype(np.float64)
    half = max(3, int(30 / 3000 * signal.size))
    features = []
    for shift in (612, 774, 1360, 1510, 450, 770, 1395, 1625, 730, 1330, 1460):
        center = int((shift - 200) / 3000 * signal.size)
        lo, hi = center - half, center + half + 1
        peak = signal[lo:hi]
        background = np.concatenate([signal[lo - 2 * half:lo], signal[hi:hi + 2 * half]])
        features.extend((peak.max(), peak.sum(), peak.mean() - background.mean()))
    features.extend((signal.max(), signal.std(), (signal > 0.3).sum(),
                     np.percentile(signal, 95) - np.percentile(signal, 5)))
    return np.asarray(features, dtype=np.float32)


def svm_predictor(files):
    import joblib

    limit = json.load(files["meta.json"])["mix_branch"]["recon_threshold"]
    scaler = joblib.load(files["mix_scaler_raw.joblib"])
    pca = joblib.load(files["mix_pca_raw.joblib"])
    ovr_scaler = joblib.load(files["ovr_scaler_raw.joblib"])
    classifiers = joblib.load(files["ovr_svms_raw.joblib"])

    def predict(corrected):
        raw = corrected.astype(np.float32)
        scaled = scaler.transform(raw[None, :])
        reduced = pca.transform(scaled)
        error = np.linalg.norm(scaled - pca.inverse_transform(reduced))
        if error > limit:
            return None, f"high PCA reconstruction error ({error:.2f})"
        features = np.hstack((reduced, peak_features(raw)[None, :]))
        inputs = ovr_scaler.transform(features)
        return [float(classifiers[i].predict_proba(inputs)[0, 1]) for i in range(3)], ""

    return predict


def cnn(x, weights):
    """CNN3_1 RamanNet in evaluation mode with saved batch-normalization statistics."""
    from torch.nn import functional as F

    def conv_bn(x, conv, norm):
        kernel = weights[conv + ".weight"]
        x = F.conv1d(x, kernel, padding=kernel.shape[-1] // 2)
        return F.batch_norm(x, weights[norm + ".running_mean"], weights[norm + ".running_var"],
                            weights[norm + ".weight"], weights[norm + ".bias"])

    def linear(x, name):
        return F.linear(x, weights[name + ".weight"], weights[name + ".bias"])

    x = F.gelu(conv_bn(x[:, None, :], "stem.0", "stem.1"))
    x = F.gelu(conv_bn(x, "stem.3", "stem.4"))
    for block in ("s1.0.", "s2.0.", "s3.0."):
        residual = x if block == "s1.0." else conv_bn(x, block + "sc.0", block + "sc.1")
        x = F.gelu(conv_bn(x, block + "c1", block + "b1"))
        x = conv_bn(x, block + "c2", block + "b2")
        gate = F.relu(linear(x.mean(dim=-1), block + "se.fc.0"))
        gate = linear(gate, block + "se.fc.2").sigmoid()
        x = F.max_pool1d(F.gelu(x * gate[:, :, None] + residual), 2)
    return linear(F.gelu(linear(x.mean(dim=-1), "head.0")), "cls")


def transformer(x, weights):
    """Transformer5_1 RamanViT1D with 32 patches, one class token and four heads."""
    import torch
    from torch.nn import functional as F

    def norm(x, name):
        return F.layer_norm(x, (128,), weights[name + ".weight"], weights[name + ".bias"])

    def linear(x, name):
        return F.linear(x, weights[name + ".weight"], weights.get(name + ".bias"))

    patches = F.pad(x, (0, 90)).reshape(1, 32, 64)
    x = norm(linear(patches, "patch_embed.proj"), "patch_embed.norm")
    x = torch.cat([weights["cls_token"], x], dim=1) + weights["pos_embed"]
    for i in range(4):
        block = f"blocks.{i}."
        qkv = linear(norm(x, block + "norm1"), block + "attn.qkv")
        q, k, v = qkv.reshape(1, 33, 3, 4, 32).permute(2, 0, 3, 1, 4).unbind(0)
        attention = ((q @ k.transpose(-2, -1)) * (32 ** -0.5)).softmax(dim=-1)
        context = (attention @ v).transpose(1, 2).reshape(1, 33, 128)
        x = x + linear(context, block + "attn.proj")
        hidden = F.gelu(linear(norm(x, block + "norm2"), block + "ffn.0"))
        x = x + linear(hidden, block + "ffn.3")
    return linear(F.gelu(linear(norm(x, "norm")[:, 0], "head.0")), "head.3")


def neural_predictor(model, files):
    import torch

    torch.set_num_threads(1)
    torch.set_num_interop_threads(1)
    weights = torch.load(next(iter(files.values())), map_location="cpu", weights_only=True)
    network = {"cnn": cnn, "transformer": transformer}[model]

    @torch.inference_mode()
    def predict(corrected):
        normalized = (corrected - corrected.min()) / np.ptp(corrected)
        inputs = torch.from_numpy(normalized.astype(np.float32))[None, :]
        return network(inputs, weights).sigmoid()[0, :3].tolist(), ""

    return predict


def infer(model, frames):
    if model not in SHA256 or not isinstance(frames, list) or not frames:
        raise ValueError("Expected a supported model and a nonempty array of spectra")
    files = verified_files(model)
    predict = svm_predictor(files) if model == "pca_svm" else neural_predictor(model, files)
    results = []
    for frame in frames:
        corrected, reason = preprocess(frame)
        scores = None
        if corrected is not None:
            scores, reason = predict(corrected)
        results.append({"scores": scores, "reason": reason})
    return results


if __name__ == "__main__":
    result = infer(sys.argv[1], json.load(sys.stdin))
    print(json.dumps(result, allow_nan=False))
