"""Lightweight FastAPI backend for SEVA relay telemetry.

Reads the 16-column CSV telemetry log configured via ``SEVA_RELAY_LOG_PATH``,
falling back to a checked-in sample fixture when the env var is unset so the
dashboard runs standalone on a laptop without ``pi4-test1``.

This service is strictly isolated from ``seva_dataset`` training scripts and
artifacts.
"""

from __future__ import annotations

import csv
import json
import math
import os
import tempfile
import threading
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from fastapi import Body, FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel

REPO_ROOT = Path(__file__).resolve().parent.parent
FIXTURE_CSV_PATH = Path(__file__).resolve().parent / "fixtures" / "relay_telemetry_sample.csv"
DEFAULT_PI_CONTROL_PATH = Path("/home/sepanx/seva_control.json")
LOCAL_CONTROL_FALLBACK_PATH = Path(__file__).resolve().parent / "seva_control.local.json"
DEFAULT_PI_CNN_STATUS_PATH = Path("/home/sepanx/seva_cnn_status.json")
LOCAL_CNN_STATUS_FALLBACK_PATH = Path(__file__).resolve().parent / "seva_cnn_status.local.json"
CNN_STALE_AFTER_S = 5.0
VALID_EVENT_STATUSES = frozenset({"pending", "confirmed_emergency", "false_alarm"})

CSV_COLUMNS = (
    "ts",
    "utc_iso",
    "local_iso",
    "id_ok",
    "gx",
    "gy",
    "gz",
    "mag_g",
    "delta_g",
    "rms_g",
    "gate_status",
    "state",
    "relay_warn_27",
    "relay_crit_22",
    "relay_buzzer_17",
    "relay_ok_23",
)

RELAY_ACTIVE_HIGH = False
GPIO_PINS = {
    "warn_27": 27,
    "crit_22": 22,
    "buzzer_17": 17,
    "ok_23": 23,
}
RMS_WINDOW_SAMPLES = 20
RMS_GATE_G = 0.015
WARN_DELTA_G = 0.08
CRIT_DELTA_G = 0.20
HOLD_S = 3.0
STALE_AFTER_S = 2.0
BENCH_BADGE_TEXT = "Bench / Pending Shake Verification"
ALARM_STATES = frozenset({"WARN", "CRIT", "CRITICAL"})


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    normalized = raw.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    return default


def _parse_binary_flag(raw: str) -> int:
    token = raw.strip().lower()
    if token in {"0", "false", "off", "low"}:
        return 0
    if token in {"1", "true", "on", "high"}:
        return 1
    raise ValueError(f"Invalid binary flag: {raw!r}")


def _parse_finite_float(raw: str) -> float:
    value = float(raw.strip())
    if not math.isfinite(value):
        raise ValueError(f"Non-finite float: {raw!r}")
    return value


def _decode_physical_gpio_level(active: bool, relay_active_high: bool) -> int:
    if relay_active_high:
        return 1 if active else 0
    return 0 if active else 1


def _resolve_epoch_ts(ts_value: float, utc_iso: str, local_iso: str) -> float:
    """Return Unix epoch seconds from ``ts`` when epoch-based, else parse ISO timestamp.

    ``seva_relay_monitor.py`` writes ``time.monotonic()`` into ``ts`` (values well below
    ``1e9``) alongside wall-clock ``utc_iso`` and ``local_iso``.
    """
    if ts_value >= 1_000_000_000.0:
        return ts_value
    for candidate in (utc_iso, local_iso):
        if not candidate:
            continue
        try:
            dt = datetime.fromisoformat(candidate)
        except ValueError:
            continue
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    return ts_value


def parse_telemetry_row(line_text: str, relay_active_high: bool = RELAY_ACTIVE_HIGH) -> dict[str, Any]:
    """Parse and validate a single 16-column SEVA relay CSV row."""
    parts = next(csv.reader([line_text]))
    if len(parts) != len(CSV_COLUMNS):
        raise ValueError(f"Expected {len(CSV_COLUMNS)} columns, got {len(parts)}")

    ts = _parse_finite_float(parts[0])
    utc_iso = parts[1].strip()
    local_iso = parts[2].strip()
    if not utc_iso or not local_iso:
        raise ValueError("Missing ISO timestamp")
    epoch_ts = _resolve_epoch_ts(ts, utc_iso, local_iso)

    id_ok = _parse_binary_flag(parts[3])
    gx = _parse_finite_float(parts[4])
    gy = _parse_finite_float(parts[5])
    gz = _parse_finite_float(parts[6])
    mag_g = _parse_finite_float(parts[7])
    delta_g = _parse_finite_float(parts[8])
    rms_g = _parse_finite_float(parts[9])

    gate_status = parts[10].strip().upper()
    state = parts[11].strip().upper()
    if not gate_status or not state:
        raise ValueError("Missing gate_status or state")

    # CSV relay columns record logical energized state (1=ON, 0=OFF);
    # physical GPIO levels follow RELAY_ACTIVE_HIGH (False -> 0=LOW when active).
    csv_warn = _parse_binary_flag(parts[12])
    csv_crit = _parse_binary_flag(parts[13])
    csv_buzzer = _parse_binary_flag(parts[14])
    csv_ok = _parse_binary_flag(parts[15])

    relays = {
        "warn_27": csv_warn == 1,
        "crit_22": csv_crit == 1,
        "buzzer_17": csv_buzzer == 1,
        "ok_23": csv_ok == 1,
    }
    gpio_levels = {
        key: _decode_physical_gpio_level(active, relay_active_high)
        for key, active in relays.items()
    }

    return {
        "ts": ts,
        "epoch_ts": epoch_ts,
        "utc_iso": utc_iso,
        "local_iso": local_iso,
        "id_ok": id_ok,
        "gx": gx,
        "gy": gy,
        "gz": gz,
        "mag_g": mag_g,
        "delta_g": delta_g,
        "rms_g": rms_g,
        "gate_status": gate_status,
        "state": state,
        "relay_warn_27": csv_warn,
        "relay_crit_22": csv_crit,
        "relay_buzzer_17": csv_buzzer,
        "relay_ok_23": csv_ok,
        "raw_gpio": gpio_levels,
        "gpio_levels": gpio_levels,
        "relays": relays,
    }


def resolve_log_source() -> tuple[Path, str]:
    """Return ``(csv_path, source_kind)`` from ``SEVA_RELAY_LOG_PATH`` or fixture fallback."""
    configured = os.environ.get("SEVA_RELAY_LOG_PATH", "").strip()
    if configured:
        return Path(configured), "live"
    return FIXTURE_CSV_PATH, "fixture"


def resolve_control_path() -> Path:
    """Return the active control JSON path from ``SEVA_CONTROL_PATH`` or Pi/local default."""
    configured = os.environ.get("SEVA_CONTROL_PATH", "").strip()
    if configured:
        return Path(configured)
    if Path("/home/sepanx").is_dir():
        return DEFAULT_PI_CONTROL_PATH
    return LOCAL_CONTROL_FALLBACK_PATH


def resolve_cnn_status_path() -> Path:
    """Return the advisory CNN status JSON path from ``SEVA_CNN_STATUS_PATH`` or Pi/local default."""
    configured = os.environ.get("SEVA_CNN_STATUS_PATH", "").strip()
    if configured:
        return Path(configured)
    if Path("/home/sepanx").is_dir():
        return DEFAULT_PI_CNN_STATUS_PATH
    return LOCAL_CNN_STATUS_FALLBACK_PATH


def read_cnn_status(now_ts: float) -> dict[str, Any]:
    """Safely read the sidecar CNN advisory JSON without failing telemetry requests."""
    default = {
        "available": False,
        "ready": False,
        "status": "unavailable",
        "label": "UNAVAILABLE",
        "verified": False,
        "prob": None,
        "logit": None,
        "threshold": 0.5,
        "buffer_samples": 0,
        "target_samples": 3000,
        "latency_ms": None,
        "stale": True,
        "updated_at": None,
    }
    path = resolve_cnn_status_path()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default
    if not isinstance(raw, dict):
        return default

    updated_at = raw.get("updated_at")
    is_stale = True
    if isinstance(updated_at, str) and updated_at:
        try:
            dt = datetime.fromisoformat(updated_at)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            is_stale = (now_ts - dt.timestamp()) > CNN_STALE_AFTER_S
        except ValueError:
            is_stale = True

    prob = raw.get("prob")
    try:
        prob_val = round(float(prob), 4) if prob is not None else None
    except (TypeError, ValueError):
        prob_val = None

    logit = raw.get("logit")
    try:
        logit_val = round(float(logit), 4) if logit is not None else None
    except (TypeError, ValueError):
        logit_val = None

    try:
        threshold_val = float(raw.get("threshold", 0.5))
    except (TypeError, ValueError):
        threshold_val = 0.5

    return {
        "available": bool(raw.get("available", False)),
        "ready": bool(raw.get("ready", False)),
        "status": str(raw.get("status", "unavailable")),
        "label": str(raw.get("label", "UNAVAILABLE")),
        "verified": bool(raw.get("verified", False)),
        "prob": prob_val,
        "logit": logit_val,
        "threshold": threshold_val,
        "buffer_samples": int(raw.get("buffer_samples", 0) or 0),
        "target_samples": int(raw.get("target_samples", 3000) or 3000),
        "latency_ms": raw.get("latency_ms"),
        "stale": is_stale,
        "updated_at": str(updated_at) if updated_at is not None else None,
    }


class MuteBuzzerRequest(BaseModel):
    muted: bool | None = None
    mute_buzzer: bool | None = None


class DrillModeRequest(BaseModel):
    enabled: bool | None = None
    drill_mode: bool | None = None


class ControlStore:
    """Thread-safe atomic reader/writer for ``seva_control.json``."""

    def __init__(self, clock: Callable[[], float]) -> None:
        self._clock = clock
        self._lock = threading.Lock()

    @staticmethod
    def default_state() -> dict[str, Any]:
        return {
            "mute_buzzer": False,
            "drill_mode": False,
            "clear_latch_seq": 0,
            "emergency_seq": 0,
            "event_status": "pending",
            "updated_at": None,
        }

    @classmethod
    def normalize_state(cls, raw: Any) -> dict[str, Any]:
        state = cls.default_state()
        if not isinstance(raw, dict):
            return state
        state["mute_buzzer"] = bool(raw.get("mute_buzzer", False))
        state["drill_mode"] = bool(raw.get("drill_mode", False))
        for seq_key in ("clear_latch_seq", "emergency_seq"):
            try:
                state[seq_key] = max(0, int(raw.get(seq_key, 0)))
            except (TypeError, ValueError):
                state[seq_key] = 0
        event_status = str(raw.get("event_status", "pending")).strip().lower()
        state["event_status"] = event_status if event_status in VALID_EVENT_STATUSES else "pending"
        updated_at = raw.get("updated_at")
        state["updated_at"] = str(updated_at) if updated_at is not None else None
        return state

    def _read_unlocked(self, path: Path) -> dict[str, Any]:
        try:
            raw_text = path.read_text(encoding="utf-8")
            parsed = json.loads(raw_text)
        except (OSError, ValueError):
            return self.default_state()
        return self.normalize_state(parsed)

    def read(self) -> tuple[dict[str, Any], Path]:
        path = resolve_control_path()
        with self._lock:
            return self._read_unlocked(path), path

    def update(self, mutator: Callable[[dict[str, Any]], None]) -> tuple[dict[str, Any], Path]:
        path = resolve_control_path()
        with self._lock:
            state = self._read_unlocked(path)
            mutator(state)
            state = self.normalize_state(state)
            now_dt = datetime.fromtimestamp(float(self._clock()), tz=timezone.utc)
            state["updated_at"] = now_dt.isoformat()

            path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path: str | None = None
            try:
                with tempfile.NamedTemporaryFile(
                    mode="w",
                    encoding="utf-8",
                    dir=path.parent,
                    prefix=".seva_control_",
                    suffix=".tmp",
                    delete=False,
                ) as tmp_file:
                    tmp_path = tmp_file.name
                    json.dump(state, tmp_file, indent=2)
                    tmp_file.write("\n")
                    tmp_file.flush()
                    os.fsync(tmp_file.fileno())
                os.replace(tmp_path, path)
            except Exception:
                if tmp_path is not None:
                    try:
                        os.unlink(tmp_path)
                    except OSError:
                        pass
                raise

            return state, path


class RelayLogReader:
    """Thread-safe incremental CSV tailer handling partial lines, truncation, and rotation."""

    def __init__(self, max_history: int = 1000) -> None:
        self._max_history = max(1, max_history)
        self._lock = threading.Lock()
        self._active_path: Path | None = None
        self._file_id: tuple[int, int] | None = None
        self._offset: int = 0
        self._first_line_sig: bytes | None = None
        self._rows: deque[dict[str, Any]] = deque(maxlen=self._max_history)

    def _reset_locked(self) -> None:
        self._file_id = None
        self._offset = 0
        self._first_line_sig = None
        self._rows.clear()

    @staticmethod
    def _is_header_row(line_text: str) -> bool:
        try:
            parts = tuple(p.strip() for p in next(csv.reader([line_text])))
        except Exception:
            return False
        return parts == CSV_COLUMNS

    def read_rows(self, relay_active_high: bool = RELAY_ACTIVE_HIGH) -> tuple[list[dict[str, Any]], Path, str, bool]:
        """Synchronize with the active CSV log and return ``(rows_oldest_first, path, source, file_exists)``."""
        target_path, source = resolve_log_source()

        with self._lock:
            if self._active_path != target_path:
                self._reset_locked()
                self._active_path = target_path

            try:
                st = target_path.stat()
            except OSError:
                self._reset_locked()
                return [], target_path, source, False

            if not target_path.is_file():
                self._reset_locked()
                return [], target_path, source, False

            file_id = (st.st_dev, st.st_ino) if st.st_ino else None

            # Detect truncation, inode rotation, or in-place replacement.
            if st.st_size < self._offset:
                self._reset_locked()
            elif self._file_id is not None and file_id is not None and file_id != self._file_id:
                self._reset_locked()
            elif self._offset > 0 and self._first_line_sig is not None:
                try:
                    with target_path.open("rb") as fh:
                        head = fh.read(len(self._first_line_sig))
                    if head != self._first_line_sig:
                        self._reset_locked()
                except OSError:
                    self._reset_locked()
                    return [], target_path, source, False

            if st.st_size > self._offset:
                try:
                    with target_path.open("rb") as fh:
                        fh.seek(self._offset)
                        chunk = fh.read()
                except OSError:
                    return list(self._rows), target_path, source, False

                if self._offset == 0 and chunk:
                    first_line = chunk.splitlines(keepends=True)[0]
                    self._first_line_sig = first_line[:128]

                lines = chunk.splitlines(keepends=True)
                consumed = 0
                for idx, raw_line in enumerate(lines):
                    is_last = idx == len(lines) - 1
                    has_newline = raw_line.endswith((b"\n", b"\r"))
                    line_text = raw_line.decode("utf-8", errors="replace").strip()

                    if not line_text:
                        consumed += len(raw_line)
                        continue

                    if self._is_header_row(line_text):
                        if is_last and not has_newline:
                            # Header may still be flushed; wait unless complete.
                            consumed += len(raw_line)
                        else:
                            consumed += len(raw_line)
                        continue

                    try:
                        parsed = parse_telemetry_row(line_text, relay_active_high=relay_active_high)
                    except ValueError:
                        if is_last and not has_newline:
                            # Partial trailing line: leave offset before it for the next poll.
                            break
                        # Corrupt complete line: skip past newline so tailing never stalls.
                        if has_newline:
                            consumed += len(raw_line)
                            continue
                        break

                    self._rows.append(parsed)
                    consumed += len(raw_line)

                self._offset += consumed
                self._file_id = file_id

            return list(self._rows), target_path, source, True


def _contract_metadata(tower_wired: bool, relay_active_high: bool) -> dict[str, Any]:
    return {
        "tower_wired": tower_wired,
        "relay_active_high": relay_active_high,
        "gpio_pins": dict(GPIO_PINS),
        "thresholds": {
            "rms_window_samples": RMS_WINDOW_SAMPLES,
            "rms_gate_g": RMS_GATE_G,
            "warn_delta_g": WARN_DELTA_G,
            "crit_delta_g": CRIT_DELTA_G,
            "hold_s": HOLD_S,
            "stale_after_s": STALE_AFTER_S,
        },
    }


def _annotate_row(row: dict[str, Any], tower_wired: bool) -> dict[str, Any]:
    alarm_active = row["state"] in ALARM_STATES
    annotated = dict(row)
    annotated["alarm_active"] = alarm_active
    annotated["alarm_badge"] = BENCH_BADGE_TEXT if (alarm_active and not tower_wired) else None
    return annotated


def create_app(now_fn: Callable[[], float] | None = None, max_history: int = 1000) -> FastAPI:
    """Create and configure the FastAPI telemetry service."""
    clock = now_fn or time.time
    reader = RelayLogReader(max_history=max_history)
    control_store = ControlStore(clock=clock)

    application = FastAPI(
        title="SEVA Relay Telemetry API",
        version="1.0.0",
        description="Lightweight relay telemetry API backed by SEVA_RELAY_LOG_PATH or fixture fallback.",
    )
    application.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["*"],
    )
    application.state.reader = reader
    application.state.control_store = control_store

    @application.get("/api/health")
    def get_health() -> dict[str, Any]:
        _, source = resolve_log_source()
        return {"status": "ok", "source": source}

    @application.get("/api/relay/control")
    def get_relay_control() -> dict[str, Any]:
        control, control_path = control_store.read()
        return {"ok": True, "control": control, "control_path": str(control_path)}

    def _trigger_emergency() -> dict[str, Any]:
        def _mutate(state: dict[str, Any]) -> None:
            state["event_status"] = "confirmed_emergency"
            state["emergency_seq"] = int(state.get("emergency_seq", 0)) + 1

        control, control_path = control_store.update(_mutate)
        return {"ok": True, "control": control, "control_path": str(control_path)}

    @application.post("/api/relay/control/confirm-emergency")
    def post_confirm_emergency() -> dict[str, Any]:
        return _trigger_emergency()

    @application.post("/api/relay/control/initiate-emergency")
    def post_initiate_emergency() -> dict[str, Any]:
        return _trigger_emergency()

    @application.post("/api/relay/control/dismiss-false-alarm")
    def post_dismiss_false_alarm() -> dict[str, Any]:
        def _mutate(state: dict[str, Any]) -> None:
            state["event_status"] = "false_alarm"
            state["clear_latch_seq"] = int(state.get("clear_latch_seq", 0)) + 1

        control, control_path = control_store.update(_mutate)
        return {"ok": True, "control": control, "control_path": str(control_path)}

    @application.post("/api/relay/control/mute-buzzer")
    def post_mute_buzzer(payload: MuteBuzzerRequest | None = Body(default=None)) -> dict[str, Any]:
        requested = None
        if payload is not None:
            requested = payload.mute_buzzer if payload.mute_buzzer is not None else payload.muted

        def _mutate(state: dict[str, Any]) -> None:
            state["mute_buzzer"] = (not bool(state.get("mute_buzzer", False))) if requested is None else bool(requested)

        control, control_path = control_store.update(_mutate)
        return {"ok": True, "control": control, "control_path": str(control_path)}

    @application.post("/api/relay/control/drill-mode")
    def post_drill_mode(payload: DrillModeRequest | None = Body(default=None)) -> dict[str, Any]:
        requested = None
        if payload is not None:
            requested = payload.drill_mode if payload.drill_mode is not None else payload.enabled

        def _mutate(state: dict[str, Any]) -> None:
            state["drill_mode"] = (not bool(state.get("drill_mode", False))) if requested is None else bool(requested)

        control, control_path = control_store.update(_mutate)
        return {"ok": True, "control": control, "control_path": str(control_path)}

    @application.get("/api/relay/latest")
    def get_relay_latest() -> dict[str, Any]:
        tower_wired = _env_bool("SEVA_TOWER_WIRED", False)
        relay_active_high = _env_bool("SEVA_RELAY_ACTIVE_HIGH", RELAY_ACTIVE_HIGH)
        rows, target_path, source, file_exists = reader.read_rows(relay_active_high=relay_active_high)
        control, _ = control_store.read()
        now = float(clock())
        cnn_status = read_cnn_status(now)

        meta = _contract_metadata(tower_wired=tower_wired, relay_active_high=relay_active_high)
        if not rows:
            return {
                **meta,
                "control": control,
                "cnn": cnn_status,
                "source": source,
                "log_path": str(target_path),
                "has_data": False,
                "file_exists": file_exists,
                "stale": True,
                "offline": True,
                "connectivity_status": "offline",
                "age_s": None,
                "effective_state": "OFFLINE",
                "alarm_active": False,
                "alarm_badge": None,
                "ts": None,
                "utc_iso": None,
                "local_iso": None,
                "id_ok": 0,
                "gx": None,
                "gy": None,
                "gz": None,
                "mag_g": None,
                "delta_g": None,
                "rms_g": None,
                "gate_status": None,
                "state": "OFFLINE",
                "raw_gpio": None,
                "relays": None,
            }

        latest = _annotate_row(rows[-1], tower_wired=tower_wired)
        sample_epoch = latest["epoch_ts"]
        age_s = round(max(0.0, now - sample_epoch), 3)
        is_age_stale = (now - sample_epoch) > STALE_AFTER_S
        is_id_ok = latest["id_ok"] == 1

        stale = is_age_stale
        offline = (not is_id_ok) or is_age_stale

        if not is_id_ok:
            connectivity_status = "offline"
            effective_state = "OFFLINE"
        elif is_age_stale:
            connectivity_status = "stale"
            effective_state = "STALE"
        else:
            connectivity_status = "online"
            effective_state = latest["state"]

        return {
            **meta,
            "control": control,
            "cnn": cnn_status,
            "source": source,
            "log_path": str(target_path),
            "has_data": True,
            "file_exists": file_exists,
            "stale": stale,
            "offline": offline,
            "connectivity_status": connectivity_status,
            "age_s": age_s,
            "effective_state": effective_state,
            **latest,
        }

    @application.get("/api/relay/history")
    def get_relay_history(
        limit: int = Query(default=100, ge=1, le=1000),
        order: str = Query(default="desc", pattern="^(asc|desc)$"),
    ) -> dict[str, Any]:
        tower_wired = _env_bool("SEVA_TOWER_WIRED", False)
        relay_active_high = _env_bool("SEVA_RELAY_ACTIVE_HIGH", RELAY_ACTIVE_HIGH)
        rows, target_path, source, file_exists = reader.read_rows(relay_active_high=relay_active_high)

        meta = _contract_metadata(tower_wired=tower_wired, relay_active_high=relay_active_high)
        sliced = rows[-limit:]
        if order == "desc":
            sliced = list(reversed(sliced))
        items = [_annotate_row(row, tower_wired=tower_wired) for row in sliced]

        if not rows:
            stale = True
            offline = True
            age_s = None
        else:
            latest = rows[-1]
            now = float(clock())
            sample_epoch = latest["epoch_ts"]
            age_s = round(max(0.0, now - sample_epoch), 3)
            is_age_stale = (now - sample_epoch) > STALE_AFTER_S
            stale = is_age_stale
            offline = (latest["id_ok"] != 1) or is_age_stale

        return {
            **meta,
            "source": source,
            "log_path": str(target_path),
            "file_exists": file_exists,
            "stale": stale,
            "offline": offline,
            "age_s": age_s,
            "count": len(items),
            "total_buffered": len(rows),
            "items": items,
        }

    # Explicit static routes for the existing vanilla dashboard only.
    # Never expose seva_dataset/ or Python training scripts.
    def _serve_frontend_file(filename: str, media_type: str) -> FileResponse:
        file_path = REPO_ROOT / filename
        if not file_path.is_file():
            raise HTTPException(status_code=404, detail=f"{filename} not found")
        return FileResponse(
            file_path,
            media_type=media_type,
            headers={"Cache-Control": "no-store, no-cache, must-revalidate"},
        )

    @application.get("/", include_in_schema=False)
    def serve_index() -> FileResponse:
        return _serve_frontend_file("index.html", "text/html")

    @application.get("/index.html", include_in_schema=False)
    def serve_index_html() -> FileResponse:
        return _serve_frontend_file("index.html", "text/html")

    @application.get("/styles.css", include_in_schema=False)
    def serve_styles() -> FileResponse:
        return _serve_frontend_file("styles.css", "text/css")

    @application.get("/settings.css", include_in_schema=False)
    def serve_settings_css() -> FileResponse:
        return _serve_frontend_file("settings.css", "text/css")

    @application.get("/app.js", include_in_schema=False)
    def serve_app_js() -> FileResponse:
        return _serve_frontend_file("app.js", "application/javascript")

    @application.get("/settings.js", include_in_schema=False)
    def serve_settings_js() -> FileResponse:
        return _serve_frontend_file("settings.js", "application/javascript")

    @application.get("/dashboard-icon.svg", include_in_schema=False)
    def serve_dashboard_icon() -> FileResponse:
        return _serve_frontend_file("dashboard-icon.svg", "image/svg+xml")

    @application.get("/settings-icon.svg", include_in_schema=False)
    def serve_settings_icon() -> FileResponse:
        return _serve_frontend_file("settings-icon.svg", "image/svg+xml")

    @application.get("/vendor/chart.umd.min.js", include_in_schema=False)
    def serve_chart_js() -> FileResponse:
        return _serve_frontend_file("vendor/chart.umd.min.js", "application/javascript")

    return application


app = create_app()
