#!/usr/bin/env python3
"""Pure-NumPy inference for SEVA's 1D seismic CNN (zero PyTorch/ONNX dependency at runtime).

Expects a 30-second window of 3-axis acceleration in g sampled at 100 Hz:
shape (3000, 3) ordered as [gz, gx, gy] (Z, N, E).
"""

from __future__ import annotations

import math
import time
from pathlib import Path
from typing import Tuple

import numpy as np

CNN_SAMPLE_HZ = 100
CNN_WINDOW_SAMPLES = 3000
CNN_DEFAULT_THRESHOLD = 0.5
CNN_NORM_EPS = 1e-4
DEFAULT_WEIGHTS_PATH = Path(__file__).resolve().parent / "seva_cnn_hardneg_np.npz"


def normalize_window(window_zne: np.ndarray, eps: float = CNN_NORM_EPS) -> np.ndarray:
    """Z-score each channel over the 30s window with a stability floor, returning (3, T) float32."""
    arr = np.asarray(window_zne, dtype=np.float32)
    if arr.ndim != 2 or arr.shape[1] != 3:
        raise ValueError(f"Expected (T, 3) window, got {arr.shape}")
    mean = arr.mean(axis=0, keepdims=True)
    std = np.maximum(arr.std(axis=0, keepdims=True), eps)
    norm = (arr - mean) / std
    return np.ascontiguousarray(norm.T, dtype=np.float32)


def _erf_approx(x: np.ndarray) -> np.ndarray:
    """Vectorized Abramowitz-Stegun erf approximation (max error ~1.5e-7)."""
    sign = np.sign(x)
    ax = np.abs(x)
    t = 1.0 / (1.0 + 0.3275911 * ax)
    poly = ((((1.061405429 * t - 1.453152027) * t + 1.421413741) * t - 0.284496736) * t + 0.254829592) * t
    return sign * (1.0 - poly * np.exp(-ax * ax))


def _gelu(x: np.ndarray) -> np.ndarray:
    return 0.5 * x * (1.0 + _erf_approx(x * 0.7071067811865475))


def _conv1d(x: np.ndarray, w: np.ndarray, b: np.ndarray, stride: int, padding: int) -> np.ndarray:
    if padding > 0:
        x = np.pad(x, ((0, 0), (padding, padding)), mode="constant")
    k = w.shape[2]
    windows = np.lib.stride_tricks.sliding_window_view(x, k, axis=1)[:, ::stride, :]
    l_out = windows.shape[1]
    col = np.transpose(windows, (0, 2, 1)).reshape(-1, l_out)
    w_mat = w.reshape(w.shape[0], -1)
    return (w_mat @ col) + b[:, None]


def _maxpool1d_k2(x: np.ndarray) -> np.ndarray:
    even_len = (x.shape[1] // 2) * 2
    return x[:, :even_len].reshape(x.shape[0], even_len // 2, 2).max(axis=2)


class SeismicCNNNumpy:
    """Fused Conv1d+BatchNorm pure-NumPy evaluator for ``SeismicCNN1D``."""

    def __init__(self, weights_path: str | Path = DEFAULT_WEIGHTS_PATH) -> None:
        path = Path(weights_path)
        if not path.is_file():
            raise FileNotFoundError(f"CNN weights file not found: {path}")
        data = np.load(path)
        self.c1_w = data["c1_w"].astype(np.float32)
        self.c1_b = data["c1_b"].astype(np.float32)
        self.c2_w = data["c2_w"].astype(np.float32)
        self.c2_b = data["c2_b"].astype(np.float32)
        self.c3_w = data["c3_w"].astype(np.float32)
        self.c3_b = data["c3_b"].astype(np.float32)
        self.fc_w = data["fc_w"].astype(np.float32).reshape(-1)
        self.fc_b = float(np.asarray(data["fc_b"]).reshape(-1)[0])

    def forward_normalized(self, x_ct: np.ndarray) -> float:
        """Run forward pass on pre-normalized (3, 3000) float32 tensor and return raw logit."""
        h = _gelu(_conv1d(x_ct, self.c1_w, self.c1_b, stride=2, padding=4))
        h = _maxpool1d_k2(h)
        h = _gelu(_conv1d(h, self.c2_w, self.c2_b, stride=2, padding=3))
        h = _maxpool1d_k2(h)
        h = _gelu(_conv1d(h, self.c3_w, self.c3_b, stride=1, padding=2))
        feat = h.mean(axis=1)
        return float(self.fc_w @ feat + self.fc_b)

    def predict_proba(self, window_zne: np.ndarray) -> Tuple[float, float, float]:
        """Normalize raw (T, 3) window in g and return ``(prob, logit, latency_ms)``."""
        t0 = time.perf_counter()
        x_ct = normalize_window(window_zne)
        logit = self.forward_normalized(x_ct)
        if logit >= 0:
            prob = 1.0 / (1.0 + math.exp(-logit))
        else:
            exp_x = math.exp(logit)
            prob = exp_x / (1.0 + exp_x)
        latency_ms = (time.perf_counter() - t0) * 1000.0
        return prob, logit, latency_ms


def _fuse_conv_bn(
    conv_w: np.ndarray,
    conv_b: np.ndarray,
    bn_w: np.ndarray,
    bn_b: np.ndarray,
    bn_mean: np.ndarray,
    bn_var: np.ndarray,
    eps: float = 1e-5,
) -> Tuple[np.ndarray, np.ndarray]:
    scale = bn_w / np.sqrt(bn_var + eps)
    w_fused = conv_w * scale[:, None, None]
    b_fused = (conv_b - bn_mean) * scale + bn_b
    return w_fused.astype(np.float32), b_fused.astype(np.float32)


def export_fused_weights(ckpt_path: Path, out_path: Path) -> None:
    import torch

    ckpt = torch.load(ckpt_path, map_location="cpu", weights_only=True)
    state = ckpt["model_state"] if "model_state" in ckpt else ckpt
    payload = {}
    for idx, (c_idx, b_idx) in enumerate([(0, 1), (4, 5), (8, 9)], start=1):
        w_f, b_f = _fuse_conv_bn(
            state[f"features.{c_idx}.weight"].numpy(),
            state[f"features.{c_idx}.bias"].numpy(),
            state[f"features.{b_idx}.weight"].numpy(),
            state[f"features.{b_idx}.bias"].numpy(),
            state[f"features.{b_idx}.running_mean"].numpy(),
            state[f"features.{b_idx}.running_var"].numpy(),
        )
        payload[f"c{idx}_w"] = w_f
        payload[f"c{idx}_b"] = b_f
    payload["fc_w"] = state["classifier.2.weight"].numpy().reshape(-1).astype(np.float32)
    payload["fc_b"] = state["classifier.2.bias"].numpy().reshape(1).astype(np.float32)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(out_path, **payload)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Export fused NumPy weights for SeismicCNN1D.")
    parser.add_argument("--ckpt", type=Path, default=Path("seva_dataset/runs/cnn1d_hardneg/best.pt"))
    parser.add_argument("--out", type=Path, default=DEFAULT_WEIGHTS_PATH)
    args = parser.parse_args()
    export_fused_weights(args.ckpt, args.out)
    print(f"Exported fused NumPy weights to {args.out} ({args.out.stat().st_size} bytes)")
