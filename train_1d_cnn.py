from __future__ import annotations

import argparse
import json
import shutil
from collections import Counter
from pathlib import Path
import numpy as np
import torch
import torch.nn as nn
from torch.utils.data import DataLoader, TensorDataset, WeightedRandomSampler

DATA_DIR = Path("seva_dataset/03_processed_npz_labeled")
OUT_DIR = Path("seva_dataset/runs/cnn1d_baseline")
REAL_NEG_SOURCES = ("real_quiet", "real_nuisance")


class SeismicCNN1D(nn.Module):
    def __init__(self, in_channels: int = 3, dropout: float = 0.25) -> None:
        super().__init__()
        self.features = nn.Sequential(
            nn.Conv1d(in_channels, 32, kernel_size=9, stride=2, padding=4),
            nn.BatchNorm1d(32),
            nn.GELU(),
            nn.MaxPool1d(2),
            nn.Conv1d(32, 64, kernel_size=7, stride=2, padding=3),
            nn.BatchNorm1d(64),
            nn.GELU(),
            nn.MaxPool1d(2),
            nn.Conv1d(64, 128, kernel_size=5, padding=2),
            nn.BatchNorm1d(128),
            nn.GELU(),
            nn.AdaptiveAvgPool1d(1),
        )
        self.classifier = nn.Sequential(
            nn.Flatten(),
            nn.Dropout(dropout),
            nn.Linear(128, 1),
        )

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return self.classifier(self.features(x)).squeeze(-1)


def normalize_windows(x: np.ndarray, eps: float = 1e-4) -> np.ndarray:
    """Per-window, per-channel z-score with an amplitude floor so noise stays stable."""
    mean = x.mean(axis=1, keepdims=True)
    std = np.maximum(x.std(axis=1, keepdims=True), eps)
    return ((x - mean) / std).astype(np.float32)


def load_split(
    split: str,
    data_dir: Path = DATA_DIR,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    z = np.load(data_dir / f"{split}.npz")
    x = np.transpose(normalize_windows(z["x"].astype(np.float32)), (0, 2, 1))  # (N, 3, 3000)
    y = z["y"].astype(np.float32)
    ev = z["event_folder"]
    src = z["source_type"] if "source_type" in z.files else np.array(["unknown"] * len(y))
    return x, y, ev, src


def make_event_aware_weights(y: np.ndarray, ev: np.ndarray) -> np.ndarray:
    pos_counts = Counter(e for e, lbl in zip(ev.tolist(), y.tolist()) if lbl == 1.0)
    n_pos = max(sum(pos_counts.values()), 1)
    n_neg = max(int((y == 0.0).sum()), 1)
    weights = np.ones(len(y), dtype=np.float64)

    for i, (lbl, e) in enumerate(zip(y.tolist(), ev.tolist())):
        if lbl == 1.0:
            # Cap inverse frequency slightly so tiny events (e.g., 14 windows) don't overfit
            weights[i] = (n_pos / max(len(pos_counts), 1)) / (pos_counts[e] ** 0.5)
        else:
            weights[i] = n_pos / n_neg
    return weights


@torch.no_grad()
def predict_probs_batched(
    model: nn.Module,
    x: np.ndarray,
    device: torch.device,
    batch_size: int = 256,
) -> np.ndarray:
    model.eval()
    probs_out: list[np.ndarray] = []
    for start in range(0, len(x), batch_size):
        xb = torch.from_numpy(x[start : start + batch_size]).to(device, non_blocking=True)
        with torch.amp.autocast("cuda", enabled=device.type == "cuda"):
            logits = model(xb)
        probs_out.append(torch.sigmoid(logits).float().cpu().numpy())
    return np.concatenate(probs_out, axis=0) if probs_out else np.zeros((0,), dtype=np.float32)


def build_sampler(
    y: np.ndarray,
    ev: np.ndarray,
    src: np.ndarray | None = None,
    hard_neg_mask: np.ndarray | None = None,
    hard_mult: float = 3.0,
) -> WeightedRandomSampler:
    weights = make_event_aware_weights(y, ev).astype(np.float64)
    if hard_neg_mask is not None:
        neg_boost = np.where(hard_neg_mask, hard_mult, 1.0)
        if src is not None:
            is_real_neg = np.isin(src, REAL_NEG_SOURCES)
            neg_boost = np.where(hard_neg_mask & is_real_neg, hard_mult * 1.5, neg_boost)
        weights = np.where(y == 0.0, weights * neg_boost, weights)
    return WeightedRandomSampler(weights=weights, num_samples=len(y), replacement=True)


def compute_selection_score(val_metrics: dict, penalty: float = 0.5) -> tuple[float, float]:
    by_src = val_metrics.get("noise_fpr_by_source", {})
    real_sources = [v for k, v in by_src.items() if k in REAL_NEG_SOURCES]
    real_noise_fpr = max(real_sources) if real_sources else float(val_metrics.get("neg_fpr", 0.0))
    score = float(val_metrics["f1"]) - penalty * real_noise_fpr
    return score, real_noise_fpr


@torch.no_grad()
def evaluate_split(
    model: nn.Module,
    x: np.ndarray,
    y: np.ndarray,
    ev: np.ndarray,
    src: np.ndarray,
    device: torch.device,
    threshold: float = 0.5,
    batch_size: int = 256,
) -> dict:
    probs = predict_probs_batched(model, x, device, batch_size=batch_size)
    preds = (probs >= threshold).astype(np.int64)
    y_int = y.astype(np.int64)

    tp = int(((preds == 1) & (y_int == 1)).sum())
    fp = int(((preds == 1) & (y_int == 0)).sum())
    fn = int(((preds == 0) & (y_int == 1)).sum())
    tn = int(((preds == 0) & (y_int == 0)).sum())

    precision = tp / (tp + fp) if (tp + fp) else 0.0
    recall = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) else 0.0
    neg_fpr = fp / (fp + tn) if (fp + tn) else 0.0

    per_event: dict[str, dict] = {}
    for event_name in sorted(set(ev.tolist())):
        mask = ev == event_name
        e_y = y_int[mask]
        e_p = preds[mask]
        if (e_y == 1).any():
            e_tp = int(((e_p == 1) & (e_y == 1)).sum())
            e_fn = int(((e_p == 0) & (e_y == 1)).sum())
            per_event[event_name] = {
                "n": int(mask.sum()),
                "recall": e_tp / (e_tp + e_fn) if (e_tp + e_fn) else 0.0,
            }
        else:
            per_event[event_name] = {
                "n": int(mask.sum()),
                "false_positive_rate": float((e_p == 1).mean()),
            }

    per_source: dict[str, float] = {}
    for s_name in sorted(set(src.tolist())):
        mask = src == s_name
        if (y_int[mask] == 0).all():
            per_source[s_name] = float((preds[mask] == 1).mean())

    return {
        "precision": precision,
        "recall": recall,
        "f1": f1,
        "neg_fpr": neg_fpr,
        "noise_fpr_by_source": per_source,
        "per_event": per_event,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Train SEVA baseline 1D CNN.")
    parser.add_argument("--data-dir", type=Path, default=DATA_DIR)
    parser.add_argument("--out-dir", type=Path, default=OUT_DIR)
    parser.add_argument("--epochs", type=int, default=40)
    parser.add_argument("--batch-size", type=int, default=64)
    parser.add_argument("--lr", type=float, default=1e-3)
    parser.add_argument("--patience", type=int, default=8)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--mine-epoch", type=int, default=12)
    parser.add_argument("--mine-thresh", type=float, default=0.35)
    parser.add_argument("--mine-mult", type=float, default=3.0)
    parser.add_argument("--fpr-penalty", type=float, default=0.5)
    args = parser.parse_args()

    torch.manual_seed(args.seed)
    np.random.seed(args.seed)

    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    data_dir = args.data_dir
    out_dir = args.out_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    if (data_dir / "manifest.json").exists():
        shutil.copy2(data_dir / "manifest.json", out_dir / "manifest.json")

    x_tr, y_tr, ev_tr, src_tr = load_split("train", data_dir=data_dir)
    x_va, y_va, ev_va, src_va = load_split("val", data_dir=data_dir)
    x_te, y_te, ev_te, src_te = load_split("test", data_dir=data_dir)

    def make_loader(hard_mask: np.ndarray | None = None) -> DataLoader:
        sampler = build_sampler(
            y_tr,
            ev_tr,
            src=src_tr,
            hard_neg_mask=hard_mask,
            hard_mult=args.mine_mult,
        )
        return DataLoader(
            TensorDataset(torch.from_numpy(x_tr), torch.from_numpy(y_tr)),
            batch_size=args.batch_size,
            sampler=sampler,
        )

    train_loader = make_loader()

    model = SeismicCNN1D().to(device)
    optimizer = torch.optim.AdamW(model.parameters(), lr=args.lr, weight_decay=1e-4)
    criterion = nn.BCEWithLogitsLoss()
    scaler = torch.amp.GradScaler("cuda", enabled=device.type == "cuda")

    best_score = -1e9
    best_val_f1 = -1.0
    best_epoch = -1
    no_improve = 0
    best_path = out_dir / "best.pt"
    mined_once = False

    for epoch in range(1, args.epochs + 1):
        if (not mined_once) and epoch == args.mine_epoch:
            tr_probs = predict_probs_batched(model, x_tr, device, batch_size=max(args.batch_size * 2, 256))
            hard_mask = (y_tr == 0.0) & (tr_probs >= args.mine_thresh)
            n_hard = int(hard_mask.sum())
            n_real_hard = int((hard_mask & np.isin(src_tr, REAL_NEG_SOURCES)).sum())
            print(
                f"[Hard-Neg Mining @ epoch {epoch}] flagged={n_hard} "
                f"(real_home={n_real_hard}) >= {args.mine_thresh}"
            )
            train_loader = make_loader(hard_mask=hard_mask)
            mined_once = True

        model.train()
        running_loss = 0.0
        for bx, by in train_loader:
            bx = bx.to(device, non_blocking=True)
            by = by.to(device, non_blocking=True)
            optimizer.zero_grad(set_to_none=True)
            with torch.amp.autocast("cuda", enabled=device.type == "cuda"):
                logits = model(bx)
                loss = criterion(logits, by)
            scaler.scale(loss).backward()
            scaler.step(optimizer)
            scaler.update()
            running_loss += float(loss.item()) * len(by)

        train_loss = running_loss / max(len(y_tr), 1)
        val_metrics = evaluate_split(
            model,
            x_va,
            y_va,
            ev_va,
            src_va,
            device,
            batch_size=max(args.batch_size * 2, 256),
        )
        val_f1 = val_metrics["f1"]
        val_score, real_noise_fpr = compute_selection_score(val_metrics, penalty=args.fpr_penalty)

        print(
            f"Epoch {epoch:02d}/{args.epochs:02d} | loss={train_loss:.4f} | "
            f"val_f1={val_f1:.4f} | val_rec={val_metrics['recall']:.4f} | "
            f"real_fpr={real_noise_fpr:.4f} | score={val_score:.4f}"
        )

        if val_score > best_score:
            best_score = val_score
            best_val_f1 = val_f1
            best_epoch = epoch
            no_improve = 0
            torch.save(
                {
                    "model_state": model.state_dict(),
                    "epoch": epoch,
                    "val_f1": val_f1,
                    "selection_score": val_score,
                    "real_noise_fpr": real_noise_fpr,
                },
                best_path,
            )
        else:
            no_improve += 1
            if no_improve >= args.patience:
                print(f"Early stopping at epoch {epoch} (best={best_epoch}, score={best_score:.4f})")
                break

    ckpt = torch.load(best_path, map_location=device, weights_only=True)
    model.load_state_dict(ckpt["model_state"])
    test_metrics = evaluate_split(
        model,
        x_te,
        y_te,
        ev_te,
        src_te,
        device,
        batch_size=max(args.batch_size * 2, 256),
    )

    report = {
        "best_epoch": best_epoch,
        "best_selection_score": best_score,
        "best_val_f1": best_val_f1,
        "test": test_metrics,
    }
    (out_dir / "metrics.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()