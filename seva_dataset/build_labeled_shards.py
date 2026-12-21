from __future__ import annotations

import argparse
import json
from pathlib import Path
import numpy as np

DATASET_ROOT = Path("seva_dataset")
IN_DIR = DATASET_ROOT / "03_processed_npz"
OUT_DIR = DATASET_ROOT / "03_processed_npz_labeled"
PROXY_DIR = DATASET_ROOT / "02_noise_proxy"

WIN_SAMPLES = 3000
FS_HZ = 100.0


def generate_adxl355_noise(
    n_windows: int,
    rng: np.random.Generator,
    sigma_min_g: float = 2e-5,
    sigma_max_g: float = 1e-4,
    drift_amp_g: float = 2e-4,
) -> np.ndarray:
    """Generate synthetic ADXL355-like 3-axis ZNE floor noise + slow thermal drift."""
    sigma = rng.uniform(sigma_min_g, sigma_max_g, size=(n_windows, 1, 3)).astype(np.float32)
    white = rng.normal(0.0, 1.0, size=(n_windows, WIN_SAMPLES, 3)).astype(np.float32) * sigma

    # Light low-frequency wander (0.1-0.5 Hz) to mimic sensor/cabinet drift
    t = np.linspace(0.0, WIN_SAMPLES / FS_HZ, WIN_SAMPLES, dtype=np.float32)[None, :, None]
    freq = rng.uniform(0.1, 0.5, size=(n_windows, 1, 3)).astype(np.float32)
    phase = rng.uniform(0.0, 2.0 * np.pi, size=(n_windows, 1, 3)).astype(np.float32)
    amp = rng.uniform(0.0, drift_amp_g, size=(n_windows, 1, 3)).astype(np.float32)
    drift = amp * np.sin(2.0 * np.pi * freq * t + phase)

    return (white + drift).astype(np.float32)


def load_proxy_windows(proxy_dir: Path) -> np.ndarray:
    """Load optional hard-negative 3-axis windows (.npy of shape (M, 3000, 3) or (T, 3))."""
    if not proxy_dir.exists():
        return np.zeros((0, WIN_SAMPLES, 3), dtype=np.float32)

    chunks: list[np.ndarray] = []
    for p in sorted(proxy_dir.rglob("*.npy")):
        arr = np.load(p).astype(np.float32)
        if arr.ndim == 3 and arr.shape[1:] == (WIN_SAMPLES, 3):
            chunks.append(arr)
        elif arr.ndim == 2 and arr.shape[1] == 3 and arr.shape[0] >= WIN_SAMPLES:
            starts = range(0, arr.shape[0] - WIN_SAMPLES + 1, WIN_SAMPLES // 2)
            chunks.append(np.stack([arr[s : s + WIN_SAMPLES] for s in starts], axis=0))

    return np.concatenate(chunks, axis=0) if chunks else np.zeros((0, WIN_SAMPLES, 3), dtype=np.float32)


def main() -> None:
    parser = argparse.ArgumentParser(description="Attach y=1 event and y=0 noise labels to SEVA shards.")
    parser.add_argument("--neg-ratio", type=float, default=1.0, help="Noise windows per positive window.")
    parser.add_argument("--sigma-min-g", type=float, default=2e-5)
    parser.add_argument("--sigma-max-g", type=float, default=1e-4)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    proxy_pool = load_proxy_windows(PROXY_DIR)
    proxy_cursor = 0

    manifest: dict[str, dict] = {
        "neg_ratio": args.neg_ratio,
        "sigma_range_g": [args.sigma_min_g, args.sigma_max_g],
        "proxy_windows_available": int(proxy_pool.shape[0]),
        "splits": {},
    }

    for split_idx, split in enumerate(("train", "val", "test")):
        src = np.load(IN_DIR / f"{split}.npz")
        x_pos = src["x"].astype(np.float32)
        ev_pos = src["event_folder"]
        n_pos = int(x_pos.shape[0])
        n_neg = int(round(n_pos * args.neg_ratio))

        rng = np.random.default_rng(args.seed + split_idx)
        n_proxy = min(n_neg, max(0, proxy_pool.shape[0] - proxy_cursor))
        n_synth = n_neg - n_proxy

        neg_chunks: list[np.ndarray] = []
        neg_events: list[str] = []
        neg_sources: list[str] = []

        if n_proxy > 0:
            neg_chunks.append(proxy_pool[proxy_cursor : proxy_cursor + n_proxy])
            proxy_cursor += n_proxy
            neg_events.extend([f"noise_proxy_{split}"] * n_proxy)
            neg_sources.extend(["proxy_hard_neg"] * n_proxy)

        if n_synth > 0:
            neg_chunks.append(
                generate_adxl355_noise(
                    n_synth,
                    rng=rng,
                    sigma_min_g=args.sigma_min_g,
                    sigma_max_g=args.sigma_max_g,
                )
            )
            neg_events.extend([f"noise_synth_{split}"] * n_synth)
            neg_sources.extend(["synth_adxl355"] * n_synth)

        x_neg = np.concatenate(neg_chunks, axis=0) if neg_chunks else np.zeros((0, WIN_SAMPLES, 3), dtype=np.float32)

        x_all = np.concatenate([x_pos, x_neg], axis=0)
        y_all = np.concatenate(
            [np.ones(n_pos, dtype=np.int64), np.zeros(n_neg, dtype=np.int64)],
            axis=0,
        )
        ev_all = np.concatenate([ev_pos, np.array(neg_events)], axis=0)
        src_all = np.array(["phivolcs_event"] * n_pos + neg_sources)

        perm = rng.permutation(len(y_all))
        x_all, y_all, ev_all, src_all = x_all[perm], y_all[perm], ev_all[perm], src_all[perm]

        np.savez_compressed(
            OUT_DIR / f"{split}.npz",
            x=x_all,
            y=y_all,
            event_folder=ev_all,
            source_type=src_all,
        )

        manifest["splits"][split] = {
            "total": int(len(y_all)),
            "pos_event": int(n_pos),
            "neg_total": int(n_neg),
            "neg_proxy": int(n_proxy),
            "neg_synth": int(n_synth),
            "shape": list(x_all.shape),
        }

    (OUT_DIR / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(json.dumps(manifest, indent=2))


if __name__ == "__main__":
    main()