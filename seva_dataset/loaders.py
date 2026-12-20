from __future__ import annotations

import io
from pathlib import Path
import numpy as np
import pandas as pd

GRAVITY_CM_S2 = 980.665
CANONICAL_MAP = {
    "UD": "Z", "HNZ": "Z", "Z": "Z",
    "NS": "N", "HNN": "N", "N": "N",
    "EW": "E", "HNE": "E", "E": "E",
}


def load_record_to_zne_g(
    path: Path,
    axis_order_raw: str,
    baseline_correct_csv: bool = True,
) -> np.ndarray:
    ext = path.suffix.lower()
    axes = [a.strip().upper() for a in axis_order_raw.split(",")]
    if len(axes) != 3:
        raise ValueError(f"Expected 3 axes, got {axis_order_raw} for {path}")

    if ext == ".1mg":
        arr = np.loadtxt(path, dtype=np.float64)
        if arr.ndim != 2 or arr.shape[1] < 4:
            raise ValueError(f"Unexpected .1mg shape {arr.shape} in {path}")
        raw_3ch = arr[:, 1:4]
    elif ext == ".csv":
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        hdr_idx = next((i for i, l in enumerate(lines[:5]) if "time" in l.lower()), 1)
        df = pd.read_csv(io.StringIO("\n".join(lines[hdr_idx:])))
        df.columns = [c.strip().upper() for c in df.columns]
        raw_3ch = np.column_stack(
            [pd.to_numeric(df[a], errors="coerce").to_numpy(dtype=np.float64) for a in axes]
        )
        if baseline_correct_csv:
            raw_3ch = raw_3ch - np.mean(raw_3ch, axis=0, keepdims=True)
    else:
        raise ValueError(f"Unsupported waveform extension {ext} for {path}")

    canon_to_col = {CANONICAL_MAP[a]: idx for idx, a in enumerate(axes)}
    zne_cms2 = np.column_stack([raw_3ch[:, canon_to_col[c]] for c in ("Z", "N", "E")])

    if not np.isfinite(zne_cms2).all():
        raise ValueError(f"Non-finite samples in {path}")

    return (zne_cms2 / GRAVITY_CM_S2).astype(np.float32)