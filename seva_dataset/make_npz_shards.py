from __future__ import annotations

import csv
import json
from pathlib import Path
import numpy as np

from seva_dataset.loaders import load_record_to_zne_g

DATASET_ROOT = Path("seva_dataset")
META_CSV = DATASET_ROOT / "metadata.csv"
OUT_DIR = DATASET_ROOT / "03_processed_npz"

WIN_SAMPLES = 3000      # 30 s at 100 Hz
STRIDE_SAMPLES = 1500   # 50% overlap


def window_trace(trace_zne: np.ndarray, win: int = WIN_SAMPLES, stride: int = STRIDE_SAMPLES) -> np.ndarray:
    if len(trace_zne) < win:
        pad = np.zeros((win - len(trace_zne), 3), dtype=np.float32)
        return np.vstack([trace_zne, pad])[None, ...]
    starts = range(0, len(trace_zne) - win + 1, stride)
    return np.stack([trace_zne[s:s + win] for s in starts], axis=0)


def main() -> None:
    splits: dict[str, list[np.ndarray]] = {"train": [], "val": [], "test": []}
    event_ids: dict[str, list[str]] = {"train": [], "val": [], "test": []}
    rng = np.random.default_rng(42)

    with META_CSV.open("r", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            split = row["split"]
            if split not in splits:
                continue
            path = DATASET_ROOT / row["file_path"]
            trace = load_record_to_zne_g(path, row["axis_order_raw"])
            wins = window_trace(trace)

            # Calibrated synthetic ADXL355-like noise mix on train/val only
            if split in {"train", "val"}:
                sigma_g = rng.uniform(2e-5, 1e-4, size=(wins.shape[0], 1, 3)).astype(np.float32)
                wins = wins + rng.normal(0.0, 1.0, size=wins.shape).astype(np.float32) * sigma_g

            splits[split].append(wins)
            event_ids[split].extend([row["event_folder"]] * wins.shape[0])

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    summary = {}
    for split, chunks in splits.items():
        x = np.concatenate(chunks, axis=0) if chunks else np.zeros((0, WIN_SAMPLES, 3), dtype=np.float32)
        np.savez_compressed(OUT_DIR / f"{split}.npz", x=x, event_folder=np.array(event_ids[split]))
        summary[split] = {"windows": int(x.shape[0]), "shape": list(x.shape)}

    (OUT_DIR / "manifest.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()