# PHIVOLCS Raw Dataset Analysis — `seva_dataset/00_raw_phivolcs`

## 1. Overview

| Item | Value |
|---|---|
| Earthquake events (folders) | 9 (2013 – 2023, M5.0 – M7.0) |
| Files | 133 (`.EVT` 50, `.1mg` 33, `.HDR` 29, `.csv` 17, `.txt` 4) |
| Unique station records | **49** (50 EVT minus 1 exact duplicate) |
| Instrument | Kinemetrics **Etna** (12‑ch unit, 3 used), 24‑bit A/D, mostly **EpiSensor** ±2 g accelerometers |
| Sampling | **100 sps** everywhere (dt = 0.01 s) |
| Components | 3‑component acceleration (N‑S, E‑W, Vertical) |
| Record lengths | 207 s – 1032 s (20 700 – 103 200 samples) |

## 2. Naming / labeling conventions

**Event folder:** `YYYY_MMDD_HHMM_M<mag>_<Region>` → e.g. `2022_0727_0043_M7.0_Abra`
**Record file:** `YYYY_MMDD_HHMM_<STN>.<ext>` → e.g. `2022_0727_0042_ISCC.1mg`

- Times are **UTC**, not Philippine time (e.g. the 2019 Central Luzon M6.1 hit at 17:11 PST = 09:11 UTC → folder `0910`).
- `HHMM` in a file name is the **record start time**, so it may be 1 min before the folder time (pre‑event buffer of 40–50 s), e.g. `0042` vs folder `0043`.
- Station codes are 3‑letter (older network: GUA, PCP, BAT, LCB, TGY…) or 4‑letter (newer network: ISCC, SIPA, INDS, BTCL…).
- **Top‑level files vs `Other Records/` subfolder:** top‑level records are generally the strongest / primary records of the event; `Other Records/` holds additional stations with lower peaks.

## 3. File types

| Ext | Format | Content |
|---|---|---|
| `.EVT` | Binary (Kinemetrics EVT, starts with `K\x01`) | Original raw recorder file: header + raw counts. Source of everything else. |
| `.HDR` / `.txt` | Text | Human‑readable dump of the EVT header. `.txt` (2013, 2015) and `.HDR` (2017+) are the **same format**. |
| `.1mg` | Text, whitespace, no header | `sample# ch1 ch2 ch3` — converted acceleration, **mean ≈ 0 (baseline‑corrected)**. |
| `.csv` | Text, 2 header lines | Line 1: `Acceleration - YYYY/MM/DD HH:MM:SS STN: <comment>`; Line 2: `Time (sec), NS, EW, UD`. Not perfectly zero‑mean (≈0.001–0.01). |

**Key header fields available** (useful for `build_metadata.py`): station code, recorder S/N, event start & trigger time, sps, duration, pre/post‑event, instrument lat/lon/elevation, GPS lat/lon, channel IDs, sensor type & S/N, sensitivity (~1.25 V/g), full‑scale (2.5 V), range (2 g), per‑channel peak (V), trigger thresholds.

> [!NOTE]
> **Units are not stated in `.1mg`/`.csv` files.** Value magnitudes (e.g. 420 at INDS for M6.4, 289 at ISCC for M7.0, ~1–7 at distant stations) strongly indicate **cm/s² (gal)**. Worth confirming with PHIVOLCS.

## 4. Channel labels

| Label set | Used by | Meaning |
|---|---|---|
| `NS, EW, UD` | Older stations (2013–2019, ISBY) | North‑South, East‑West, Up‑Down |
| `HNN, HNE, HNZ` | Newer stations (2022–2023 + LCB/TGY in 2023) | SEED codes: H=high‑rate, N=accelerometer, N/E/Z = North/East/Vertical |

Both map to the same N / E / Z components — normalize them to one scheme.

## 5. Per‑event inventory

Peak = max |demeaned acceleration| over horizontal components (likely gal).

| Event | Files available | Stations (top‑level) | Stations (Other Records) | Max horiz. peak |
|---|---|---|---|---|
| 2013‑04‑04 M5.4 Central Luzon | EVT, 1mg, txt | GUA, PCP | – | 13.9 (PCP) |
| 2015‑01‑10 M5.9 Zambales | EVT, 1mg, txt | IBA, PCP | – | 55.4 (IBA) |
| 2017‑04‑04 M5.5 Batangas | **EVT + CSV only** (no 1mg/HDR) | 17: LQP, SPL, BAT, BNR, CAV, CCL, GQP, IBA, LCB, LCQ, MAR, PLR, RDR, SPC, TGY, TNB, TRC | – | 99.2 (BAT) |
| 2017‑04‑08 M5.6 Batangas | EVT, 1mg, HDR | BAT | LCB, TGY, TNB | 129.4 (BAT) |
| 2019‑04‑22 M6.1 Central Luzon | EVT, 1mg, HDR | CSF, GUA, OLC2 | DBM, PAC, PCP | 165.1 (GUA) |
| 2020‑05‑23 M5.1 San Luis, Aurora | EVT, 1mg, HDR | PCP | – | 18.4 (PCP) |
| 2022‑07‑27 M7.0 Abra | EVT, 1mg, HDR | ISCC, SIPA, ISNR | ISBY, ISSD, SIPA (dup), LUBN, LUNG | 288.7 (ISCC) |
| 2022‑10‑25 M6.4 Abra | EVT, 1mg, HDR | INDS, INSN, SIPA | INPY, ISSD, PIPA | 420.3 (INDS) |
| 2023‑10‑13 M5.0 Batangas | EVT, 1mg, HDR | BTCL, BTRS, LCB, TGY | – | 48.2 (BTCL) |

Stations recurring across events: **PCP** (4 events), **LCB, TGY** (3), **GUA, IBA, BAT, SIPA, ISSD** (2).

## 6. Issues & anomalies found

> [!WARNING]
> **1. LQP and SPL (2017‑04‑04) are probably not the M5.5 mainshock.** LQP starts 12:50:46 and lasts 286 s (ends 12:55:32); SPL starts 12:53:52 and lasts 313 s (ends 12:59:05). The mainshock was ~12:58 UTC, so LQP ends *before* it, and SPL only catches its first seconds, if any. Both have very low peaks (3–4.5). These look like **foreshock** records filed under the mainshock.

> [!WARNING]
> **2. DBM (2019) has a non‑standard channel order: `NS, UD, EW`.** The `.1mg` columns keep the recorder order, so column 2 is vertical, not EW. This is consistent with the data (col2 peak 16.1 < col3 35.1). Any loader that assumes `ch1=N, ch2=E, ch3=Z` will **swap components for this station**. Always read the column order from the header's `Chan ID`.

**3. Exact duplicate:** `2022_0727_0042_SIPA` (.1mg/.EVT/.HDR) exists both at top level and in `Other Records/` (MD5 identical). Deduplicate.

**4. DBM metadata quality:** older 2g FBA sensor (s/n 0, 51 Hz natural freq vs ~200 Hz EpiSensor), **no GPS fix** (GPS lat/lon = 0.00), coordinates manually entered and rounded (14.600, 120.987), header peaks at t≈0.1–0.2 s (suspicious). Treat with caution.

**5. Format inconsistencies across events:**
- 2017‑04‑04 has only CSV + EVT (no `.1mg`/`.HDR`) and uses `EVT Files/` + `CSV Files/` subfolders instead of top‑level + `Other Records/`.
- 2013/2015 use `.txt` headers; later events use `.HDR`.
- `2022_1025_1458_INDS.evt` has a **lowercase extension**; case‑sensitive globbing (`*.EVT`) on Linux will miss it.
- CSV has time in seconds; `.1mg` has a sample index (time = (idx‑1)/100).
- 2017‑04‑04 also lacks headers, so station coordinates/sensitivities for its 17 stations must come from the EVT binary or other events' headers.

**6. Uneven event coverage:** 1 event (2017‑04‑04) holds 17 of 49 records; 2020 has only 1. Magnitude labels are in the folder names only; distance, depth, and epicenter are **not** in the dataset and must be added from a catalog.

## 7. Recommendations for preprocessing

1. Build a single metadata table by parsing the `.HDR`/`.txt` headers (station, lat/lon, start time, channel order, sensitivity), and parse the EVT binary for 2017‑04‑04.
2. Normalize channels to N/E/Z **using the header `Chan ID` order** (fixes DBM).
3. Drop the duplicate SIPA, and review or relabel LQP/SPL.
4. Use case‑insensitive extension matching.
5. Add an event catalog (epicenter, depth, Mw) to compute epicentral/hypocentral distances.
6. Confirm units (gal assumed) and the processing applied to `.1mg` (baseline correction confirmed; filtering unknown).
