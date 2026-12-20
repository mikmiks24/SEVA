from __future__ import annotations

import csv
import hashlib
import re
from pathlib import Path

DATASET_ROOT = Path("seva_dataset")
RAW_ROOT = DATASET_ROOT / "00_raw_phivolcs"
OUT_CSV = DATASET_ROOT / "metadata.csv"

EVENT_RE = re.compile(r"(\d{4}_\d{4}_\d{4}_M[\d.]+_[^/\\]+)")
MAG_RE = re.compile(r"_M([\d.]+)_")
FILE_PREFIX_RE = re.compile(r"^(\d{4}_\d{4})_([A-Za-z0-9]+)$")

QUARANTINE_KEYS = {
    ("2017_0404_1258_M5.5_Batangas", "2017_0404_1250_LQP"),
    ("2017_0404_1258_M5.5_Batangas", "2017_0404_1253_SPL"),
}

AXIS_OVERRIDES = {
    ("2019_0422_0910_M6.1_Central Luzon", "2019_0422_0910_DBM"): "NS,UD,EW",
}

MANUAL_SPLIT_OVERRIDES = {
    "2013_0404_0227_M5.4_Central Luzon": "train",
    "2015_0110_1931_M5.9_Zambales": "train",
    "2017_0404_1258_M5.5_Batangas": "train",
    "2017_0408_0707_M5.6_Batangas": "val",
    "2020_0523_0210_M5.1_San Luis Aurora": "train",
    "2022_0727_0043_M7.0_Abra": "train",
    "2022_1025_1459_M6.4_Abra": "test",
    "2023_1013_0024_M5.0_Batangas": "test",
    # 2019_0422_0910_M6.1_Central Luzon falls into train (or move to val/test if you want)
}


def md5_file(path: Path) -> str:
    h = hashlib.md5()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def assign_split(event_folder: str) -> str:
    if event_folder in MANUAL_SPLIT_OVERRIDES:
        return MANUAL_SPLIT_OVERRIDES[event_folder]
    digest = hashlib.sha256(event_folder.encode("utf-8")).hexdigest()
    bucket = int(digest[:8], 16) / 0xFFFFFFFF
    if bucket < 0.70:
        return "train"
    if bucket < 0.85:
        return "val"
    return "test"


def infer_axis_order(event_folder: str, station: str, year: int) -> str:
    key = (event_folder, station)
    if key in AXIS_OVERRIDES:
        return AXIS_OVERRIDES[key]
    if year >= 2022 or (year == 2023 and station in {"LCB", "TGY"}):
        return "HNN,HNE,HNZ"
    return "NS,EW,UD"


def main() -> None:
    if not RAW_ROOT.exists():
        raise FileNotFoundError(f"Missing {RAW_ROOT}")

    candidates = [
        p for p in RAW_ROOT.rglob("*")
        if p.is_file() and p.suffix.lower() in {".1mg", ".csv"}
    ]

    seen_hashes: dict[str, Path] = {}
    rows: list[dict[str, str]] = []

    for path in sorted(candidates):
        rel_parts = path.relative_to(RAW_ROOT).parts
        event_folder = next((part for part in rel_parts if EVENT_RE.search(part)), rel_parts[0])
        m_file = FILE_PREFIX_RE.match(path.stem)
        station = m_file.group(2).upper() if m_file else path.stem.upper()
        year = int(event_folder[:4]) if event_folder[:4].isdigit() else 0

        digest = md5_file(path)
        is_dup = digest in seen_hashes
        if not is_dup:
            seen_hashes[digest] = path

        mag_match = MAG_RE.search(event_folder)
        magnitude = mag_match.group(1) if mag_match else ""
        is_other_records = "other records" in {part.lower() for part in rel_parts}
        quarantined = (event_folder, station) in QUARANTINE_KEYS

        rows.append(
            {
                "event_folder": event_folder,
                "station": station,
                "ext": path.suffix.lower(),
                "tier": "other" if is_other_records else "primary",
                "file_path": path.relative_to(DATASET_ROOT).as_posix(),
                "md5": digest,
                "duplicate_of_earlier": "1" if is_dup else "0",
                "quarantined": "1" if quarantined else "0",
                "fs_hz": "100.0",
                "axis_order_raw": infer_axis_order(event_folder, station, year),
                "baseline_corrected": "1" if path.suffix.lower() == ".1mg" else "0",
                "magnitude": magnitude,
                "split": "quarantine" if quarantined else assign_split(event_folder),
            }
        )

    best_by_record: dict[tuple[str, str], dict[str, str]] = {}
    for r in rows:
        if r["duplicate_of_earlier"] == "1":
            continue
        key = (r["event_folder"], r["station"])
        prev = best_by_record.get(key)
        if prev is None or (prev["ext"] != ".1mg" and r["ext"] == ".1mg"):
            best_by_record[key] = r

    selected = sorted(best_by_record.values(), key=lambda x: (x["event_folder"], x["station"]))
    OUT_CSV.parent.mkdir(parents=True, exist_ok=True)
    with OUT_CSV.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(selected[0].keys()))
        writer.writeheader()
        writer.writerows(selected)

    print(f"Saved {len(selected)} unique records to {OUT_CSV}")


if __name__ == "__main__":
    main()