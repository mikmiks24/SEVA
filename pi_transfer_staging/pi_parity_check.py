from __future__ import annotations

import argparse
from pathlib import Path
import numpy as np
import torch
from train_1d_cnn import SeismicCNN1D, normalize_windows


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--ckpt", type=Path, default=Path("seva_dataset/runs/cnn1d_hardneg/best.pt"))
    parser.add_argument("--split-npz", type=Path, default=Path("seva_dataset/03_processed_npz_hardneg/test.npz"))
    parser.add_argument("--out-dir", type=Path, default=Path("seva_dataset/runs/cnn1d_hardneg/parity_ref"))
    parser.add_argument("--onnx-out", type=Path, default=Path("seva_dataset/runs/cnn1d_hardneg/model.onnx"))
    parser.add_argument("--max-windows", type=int, default=256)
    parser.add_argument("--opset", type=int, default=17)
    args = parser.parse_args()

    args.out_dir.mkdir(parents=True, exist_ok=True)
    args.onnx_out.parent.mkdir(parents=True, exist_ok=True)

    z = np.load(args.split_npz)
    x_norm = np.transpose(normalize_windows(z["x"].astype(np.float32)), (0, 2, 1))[: args.max_windows]
    y = z["y"].astype(np.float32)[: args.max_windows]

    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    model = SeismicCNN1D().to(device)
    ckpt = torch.load(args.ckpt, map_location=device, weights_only=True)
    model.load_state_dict(ckpt["model_state"])
    model.eval()

    logits_list = []
    with torch.no_grad():
        for i in range(0, len(x_norm), 64):
            xb = torch.from_numpy(x_norm[i : i + 64]).to(device)
            logits_list.append(model(xb).float().cpu().numpy())
    logits_pt = np.concatenate(logits_list, axis=0).reshape(-1)

    np.savez_compressed(args.out_dir / "ref_logits.npz", x=x_norm, y=y, logits_pt=logits_pt)

    # Export static batch=1 ONNX for clean Pi 4 CPU/TFLite conversion
    dummy = torch.from_numpy(x_norm[:1]).to(device)
    torch.onnx.export(
        model,
        dummy,
        args.onnx_out,
        input_names=["input"],
        output_names=["logits"],
        opset_version=args.opset,
        do_constant_folding=True,
    )
    print(f"Saved {args.out_dir / 'ref_logits.npz'} (N={len(x_norm)}) and {args.onnx_out}")


if __name__ == "__main__":
    main()