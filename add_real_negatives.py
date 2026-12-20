from pathlib import Path
import numpy as np

SRC_DIR = Path("seva_dataset/03_processed_npz_labeled")
DST_DIR = Path("seva_dataset/03_processed_npz_hardneg")
PROXY_DIR = Path("seva_dataset/02_noise_proxy")

WIN = 3000
STRIDE = 100

def slice_contiguous_splits(arr: np.ndarray, name: str, source_type: str):
    n = len(arr)
    t_end = int(n * 0.70)
    v_end = int(n * 0.85)
    segments = [
        ("train", arr[:t_end]),
        ("val",   arr[t_end:v_end]),
        ("test",  arr[v_end:]),
    ]
    out = {}
    for split, seg in segments:
        wins = [seg[i:i + WIN] for i in range(0, len(seg) - WIN + 1, STRIDE)]
        if wins:
            x = np.stack(wins).astype(np.float32)
            out[split] = (
                x,
                np.zeros(len(wins), dtype=np.float32),
                np.array([name] * len(wins)),
                np.array([source_type] * len(wins)),
            )
    return out

def main():
    DST_DIR.mkdir(parents=True, exist_ok=True)
    captures = [
        ("home_quiet_01", "real_quiet"),
        ("home_nuisance_01", "real_nuisance"),
    ]

    for split in ["train", "val", "test"]:
        z = np.load(SRC_DIR / f"{split}.npz")
        arrays = {k: z[k] for k in z.files}
        x_list = [arrays["x"].astype(np.float32)]
        y_list = [arrays["y"].astype(np.float32)]
        ev_list = [arrays["event_folder"]]
        src_list = [arrays["source_type"] if "source_type" in arrays else np.array(["unknown"] * len(arrays["y"]))]

        for stem, stype in captures:
            npy_path = PROXY_DIR / f"{stem}.npy"
            if not npy_path.exists():
                continue
            arr = np.load(npy_path).astype(np.float32)
            splits = slice_contiguous_splits(arr, stem, stype)
            if split in splits:
                nx, ny, nev, nsrc = splits[split]
                x_list.append(nx)
                y_list.append(ny)
                ev_list.append(nev)
                src_list.append(nsrc)

        merged = {
            "x": np.concatenate(x_list, axis=0),
            "y": np.concatenate(y_list, axis=0),
            "event_folder": np.concatenate(ev_list, axis=0),
            "source_type": np.concatenate(src_list, axis=0),
        }
        for k, v in arrays.items():
            if k not in merged and v.shape[0] == arrays["y"].shape[0]:
                merged[k] = v

        np.savez_compressed(DST_DIR / f"{split}.npz", **merged)
        neg_srcs = merged["source_type"][merged["y"] == 0]
        uniq, cnts = np.unique(neg_srcs, return_counts=True)
        print(f"{split}: total={len(merged['y'])} pos={int((merged['y']==1).sum())} neg={int((merged['y']==0).sum())} neg_by_src={dict(zip(uniq.tolist(), cnts.tolist()))}")

if __name__ == "__main__":
    main()
