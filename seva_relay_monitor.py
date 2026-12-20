#!/usr/bin/env python3
import csv
import json
import math
import os
import signal
import sys
import tempfile
import threading
import time
from collections import deque
from datetime import datetime, timezone

try:
    import numpy as np
except ImportError:  # pragma: no cover
    np = None

try:
    from seva_cnn_infer import (
        CNN_DEFAULT_THRESHOLD,
        CNN_WINDOW_SAMPLES,
        DEFAULT_WEIGHTS_PATH,
        SeismicCNNNumpy,
    )
except ImportError:  # pragma: no cover
    SeismicCNNNumpy = None
    CNN_WINDOW_SAMPLES = 3000
    CNN_DEFAULT_THRESHOLD = 0.5
    DEFAULT_WEIGHTS_PATH = "seva_cnn_hardneg_np.npz"

try:
    import spidev
except ImportError:  # pragma: no cover - only runs on Raspberry Pi hardware
    spidev = None

try:
    from gpiozero import OutputDevice
except ImportError:  # pragma: no cover - only runs on Raspberry Pi hardware
    OutputDevice = None

# SPI / ADXL355 configuration
SPI_BUS = 0
SPI_DEVICE = 0
SPI_SPEED_HZ = 1_000_000
ADXL355_DEVID_AD = 0x00
ADXL355_DEVID_MST = 0x01
ADXL355_PARTID = 0x02
ADXL355_STATUS = 0x04
ADXL355_FIFO_ENTRIES = 0x05
ADXL355_XDATA3 = 0x08
ADXL355_RANGE = 0x2C
ADXL355_SYNC = 0x2B
ADXL355_POWER_CTL = 0x2D
ADXL355_RESET = 0x2F

# Relay GPIO pins (BCM)
WARN_GPIO = 27      # IN1 - Yellow (WARNING only)
CRIT_GPIO = 22      # IN2 - Red (CRITICAL only)
BUZZER_GPIO = 17    # IN3 - Purple buzzer (CRITICAL only)
OK_GPIO = 23        # IN4 - Green (NOMINAL only)
RELAY_ACTIVE_HIGH = False

# Thresholds (g)
WARN_DELTA_G = 0.08
CRIT_DELTA_G = 0.20
RMS_WINDOW = 20
SAMPLE_PERIOD_S = 0.05
SPI_SAMPLE_PERIOD_S = 0.01          # 100 Hz SPI sampling for 30s CNN window
CSV_DOWNSAMPLE = 5                  # 100 Hz / 5 = 20 Hz CSV & RMS cadence

# CNN advisory inference configuration
CNN_WEIGHTS_PATH = os.environ.get("SEVA_CNN_WEIGHTS_PATH", str(DEFAULT_WEIGHTS_PATH))
CNN_STATUS_PATH = os.environ.get("SEVA_CNN_STATUS_PATH", "/home/sepanx/seva_cnn_status.json")
CNN_THRESHOLD = float(os.environ.get("SEVA_CNN_THRESHOLD", str(CNN_DEFAULT_THRESHOLD)))
CNN_EVAL_INTERVAL_S = 1.0

# Relay hold & post-event latch timers (seconds)
HOLD_S = 3.0
WARN_HOLD_S = 15.0
CRIT_HOLD_S = 300.0                 # 5 min (change to 600.0 for 10 min)
BUZZER_HOLD_S = 300.0               # lower to e.g. 60.0 to silence buzzer earlier
CRITICAL_RETRIGGER_ON_WARNING = True
STALE_AFTER_S = 2.0

# Operator control polling & debounce
CONTROL_PATH = os.environ.get("SEVA_CONTROL_PATH", "/home/sepanx/seva_control.json")
AUDIT_LOG_PATH = os.environ.get("SEVA_AUDIT_LOG_PATH", "/home/sepanx/seva_control_audit.jsonl")
CONTROL_POLL_S = 0.5
POST_DISMISS_DEBOUNCE_S = 1.0

# CSV log output
LOG_PATH = os.environ.get("SEVA_RELAY_LOG_PATH", "/home/sepanx/seva_relay_log.csv")
CSV_HEADER = [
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
]

_STOP = False


def _handle_signal(_signum, _frame):
    global _STOP
    _STOP = True


class RelayBank:
    def __init__(self, active_high=False):
        if OutputDevice is None:
            raise RuntimeError("gpiozero is required on Raspberry Pi hardware")
        self.active_high = active_high
        self.warn = OutputDevice(WARN_GPIO, active_high=active_high, initial_value=False)
        self.crit = OutputDevice(CRIT_GPIO, active_high=active_high, initial_value=False)
        self.buzzer = OutputDevice(BUZZER_GPIO, active_high=active_high, initial_value=False)
        self.ok = OutputDevice(OK_GPIO, active_high=active_high, initial_value=False)
        self.warn_state = False
        self.crit_state = False
        self.buzzer_state = False
        self.ok_state = False

    @staticmethod
    def _set_device(device, active):
        if active:
            device.on()
        else:
            device.off()

    def apply(self, state):
        next_ok = state == "NOMINAL"
        next_warn = state == "WARNING"
        next_crit = state == "CRITICAL"
        self.apply_outputs(
            ok=next_ok,
            warn=next_warn,
            crit=next_crit,
            buzzer=next_crit,
        )

    def apply_outputs(self, ok, warn, crit, buzzer):
        self._set_device(self.ok, ok)
        self._set_device(self.warn, warn)
        self._set_device(self.crit, crit)
        self._set_device(self.buzzer, buzzer)
        self.ok_state = bool(ok)
        self.warn_state = bool(warn)
        self.crit_state = bool(crit)
        self.buzzer_state = bool(buzzer)

    def close(self):
        self.apply_outputs(ok=False, warn=False, crit=False, buzzer=False)
        for dev in (self.warn, self.crit, self.buzzer, self.ok):
            try:
                dev.close()
            except Exception:
                pass


class ADXL355SPI:
    def __init__(self, bus=SPI_BUS, device=SPI_DEVICE, speed_hz=SPI_SPEED_HZ):
        if spidev is None:
            raise RuntimeError("spidev is required on Raspberry Pi hardware")
        self.spi = spidev.SpiDev()
        self.spi.open(bus, device)
        self.spi.max_speed_hz = speed_hz
        self.spi.mode = 0

    def read_reg(self, reg):
        resp = self.spi.xfer2([(reg << 1) | 0x01, 0x00])
        return resp[1]

    def write_reg(self, reg, val):
        self.spi.xfer2([(reg << 1) & 0xFE, val & 0xFF])

    def init_sensor(self):
        dev_id = self.read_reg(ADXL355_DEVID_AD)
        mst_id = self.read_reg(ADXL355_DEVID_MST)
        part_id = self.read_reg(ADXL355_PARTID)
        id_ok = (dev_id == 0xAD and mst_id == 0x1D and part_id == 0xED)

        # Standby -> configure +/-2g -> measurement mode
        self.write_reg(ADXL355_POWER_CTL, 0x01)
        time.sleep(0.02)
        self.write_reg(ADXL355_RANGE, 0x01)
        self.write_reg(ADXL355_SYNC, 0x00)
        self.write_reg(ADXL355_POWER_CTL, 0x00)
        time.sleep(0.05)
        return id_ok

    @staticmethod
    def _twos_comp_20(raw):
        if raw & 0x80000:
            raw -= 1 << 20
        return raw

    def read_xyz_g(self):
        raw = self.spi.xfer2([(ADXL355_XDATA3 << 1) | 0x01] + [0x00] * 9)[1:]
        vals = []
        for i in range(0, 9, 3):
            v = (raw[i] << 12) | (raw[i + 1] << 4) | (raw[i + 2] >> 4)
            vals.append(self._twos_comp_20(v) / 256000.0)
        return vals[0], vals[1], vals[2]

    def close(self):
        try:
            self.spi.close()
        except Exception:
            pass


def ensure_csv_header(path):
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    need_header = not os.path.exists(path) or os.path.getsize(path) == 0
    if need_header:
        with open(path, "w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(CSV_HEADER)


def classify_raw(delta_g):
    if delta_g >= CRIT_DELTA_G:
        return "CRITICAL"
    if delta_g >= WARN_DELTA_G:
        return "WARNING"
    return "NOMINAL"


def default_control_state():
    return {
        "mute_buzzer": False,
        "drill_mode": False,
        "clear_latch_seq": 0,
        "emergency_seq": 0,
        "event_status": "pending",
        "updated_at": None,
    }


def read_control_safe(control_path):
    """Read control JSON without raising or blocking on partial/missing files."""
    state = default_control_state()
    try:
        with open(control_path, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except (OSError, ValueError, TypeError):
        return state
    if not isinstance(raw, dict):
        return state
    state["mute_buzzer"] = bool(raw.get("mute_buzzer", False))
    state["drill_mode"] = bool(raw.get("drill_mode", False))
    for key in ("clear_latch_seq", "emergency_seq"):
        try:
            state[key] = max(0, int(raw.get(key, 0)))
        except (TypeError, ValueError):
            state[key] = 0
    ev = str(raw.get("event_status", "pending")).strip().lower()
    state["event_status"] = ev if ev in ("pending", "confirmed_emergency", "false_alarm") else "pending"
    updated_at = raw.get("updated_at")
    state["updated_at"] = str(updated_at) if updated_at is not None else None
    return state


def write_json_atomic(target_path, payload):
    """Write ``payload`` as JSON atomically via a same-directory temp file."""
    parent = os.path.dirname(target_path) or "."
    try:
        os.makedirs(parent, exist_ok=True)
        tmp_path = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=parent,
                prefix=".seva_tmp_",
                suffix=".tmp",
                delete=False,
            ) as tmp:
                tmp_path = tmp.name
                json.dump(payload, tmp, indent=2)
                tmp.write("\n")
                tmp.flush()
                os.fsync(tmp.fileno())
            os.replace(tmp_path, target_path)
            return True
        except Exception:
            if tmp_path is not None:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
            raise
    except OSError as exc:
        print(f"[WARN] failed to write JSON {target_path}: {exc}", flush=True)
        return False


def write_control_atomic(control_path, updates):
    """Merge ``updates`` into ``control_path`` atomically via temp file + ``os.replace``."""
    state = read_control_safe(control_path)
    state.update(updates)
    state["updated_at"] = datetime.now(timezone.utc).isoformat()
    if write_json_atomic(control_path, state):
        return state
    return None


class CNNInferenceWorker:
    """Non-blocking background worker running 1D CNN advisory checks every 1s."""

    def __init__(
        self,
        weights_path=CNN_WEIGHTS_PATH,
        status_path=CNN_STATUS_PATH,
        threshold=CNN_THRESHOLD,
        eval_interval_s=CNN_EVAL_INTERVAL_S,
    ):
        self.weights_path = weights_path
        self.status_path = status_path
        self.threshold = float(threshold)
        self.eval_interval_s = float(eval_interval_s)
        self._ring = deque(maxlen=CNN_WINDOW_SAMPLES)
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread = None
        self._model = None
        self._init_error = None

        if SeismicCNNNumpy is not None and np is not None:
            try:
                self._model = SeismicCNNNumpy(self.weights_path)
            except Exception as exc:
                self._init_error = str(exc)
                print(f"[WARN] CNN advisory disabled ({exc})", flush=True)
        else:
            self._init_error = "numpy or seva_cnn_infer unavailable"

    def push(self, gz, gx, gy):
        with self._lock:
            self._ring.append((float(gz), float(gx), float(gy)))

    def evaluate_once(self):
        with self._lock:
            count = len(self._ring)
            snapshot = np.array(self._ring, dtype=np.float32) if (count >= CNN_WINDOW_SAMPLES and np is not None) else None

        now_iso = datetime.now(timezone.utc).isoformat()
        if self._model is None:
            payload = {
                "available": False,
                "ready": False,
                "status": "unavailable",
                "label": "UNAVAILABLE",
                "verified": False,
                "prob": None,
                "logit": None,
                "threshold": self.threshold,
                "buffer_samples": count,
                "target_samples": CNN_WINDOW_SAMPLES,
                "latency_ms": None,
                "error": self._init_error,
                "updated_at": now_iso,
            }
            write_json_atomic(self.status_path, payload)
            return payload

        if snapshot is None:
            payload = {
                "available": True,
                "ready": False,
                "status": "warming_up",
                "label": "WARMING_UP",
                "verified": False,
                "prob": None,
                "logit": None,
                "threshold": self.threshold,
                "buffer_samples": count,
                "target_samples": CNN_WINDOW_SAMPLES,
                "latency_ms": None,
                "updated_at": now_iso,
            }
            write_json_atomic(self.status_path, payload)
            return payload

        prob, logit, latency_ms = self._model.predict_proba(snapshot)
        verified = prob >= self.threshold
        payload = {
            "available": True,
            "ready": True,
            "status": "seismic" if verified else "nuisance",
            "label": "SEISMIC" if verified else "NUISANCE",
            "verified": bool(verified),
            "prob": round(prob, 4),
            "logit": round(logit, 4),
            "threshold": self.threshold,
            "buffer_samples": count,
            "target_samples": CNN_WINDOW_SAMPLES,
            "latency_ms": round(latency_ms, 2),
            "updated_at": now_iso,
        }
        write_json_atomic(self.status_path, payload)
        return payload

    def _run(self):
        while not self._stop_event.is_set():
            try:
                self.evaluate_once()
            except Exception as exc:
                print(f"[WARN] CNN inference error: {exc}", flush=True)
            self._stop_event.wait(self.eval_interval_s)

    def start(self):
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name="seva-cnn-worker", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=1.5)
            self._thread = None


def append_audit_entry(audit_path, entry):
    """Append an operator/monitor audit event safely without interrupting sampling."""
    try:
        parent = os.path.dirname(audit_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(audit_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry) + "\n")
    except OSError as exc:
        print(f"[WARN] audit log write failed: {exc}", flush=True)


class RelayStateController:
    """Encapsulates latch timers, 0.5s control polling, and relay output decisions."""

    def __init__(self, control_path=CONTROL_PATH, audit_path=AUDIT_LOG_PATH, start_now=None):
        self.control_path = control_path
        self.audit_path = audit_path
        self.hold_until = 0.0
        self.warn_until = 0.0
        self.crit_until = 0.0
        self.buzzer_until = 0.0
        self.dismiss_debounce_until = 0.0
        self.latched_state = "NOMINAL"
        self.mute_buzzer = False
        self.drill_mode = False
        self.last_poll_at = start_now

        initial_ctrl = read_control_safe(self.control_path)
        self.mute_buzzer = initial_ctrl["mute_buzzer"]
        self.drill_mode = initial_ctrl["drill_mode"]
        self.last_clear_seq = initial_ctrl["clear_latch_seq"]
        self.last_emergency_seq = initial_ctrl["emergency_seq"]
        self.event_status = initial_ctrl["event_status"]

    def poll_control(self, now):
        if self.last_poll_at is not None and (now - self.last_poll_at) < CONTROL_POLL_S:
            return
        self.last_poll_at = now
        ctrl = read_control_safe(self.control_path)
        self.mute_buzzer = ctrl["mute_buzzer"]
        self.drill_mode = ctrl["drill_mode"]
        self.event_status = ctrl["event_status"]

        if ctrl["clear_latch_seq"] > self.last_clear_seq:
            seq = ctrl["clear_latch_seq"]
            prior_state = self.latched_state
            remaining_hold = round(
                max(0.0, self.crit_until - now, self.warn_until - now, self.hold_until - now),
                3,
            )
            self.last_clear_seq = seq
            self.latched_state = "NOMINAL"
            self.hold_until = 0.0
            self.warn_until = 0.0
            self.crit_until = 0.0
            self.buzzer_until = 0.0
            self.dismiss_debounce_until = now + POST_DISMISS_DEBOUNCE_S

            audit = {
                "ts_utc": datetime.now(timezone.utc).isoformat(),
                "action": "dismiss_false_alarm",
                "seq": seq,
                "prior_state": prior_state,
                "remaining_hold_s": remaining_hold,
            }
            print(
                f"[AUDIT] dismiss_false_alarm seq={seq} prior_state={prior_state} remaining_hold={remaining_hold:.1f}s",
                flush=True,
            )
            append_audit_entry(self.audit_path, audit)

        if ctrl["emergency_seq"] > self.last_emergency_seq:
            seq = ctrl["emergency_seq"]
            prior_state = self.latched_state
            self.last_emergency_seq = seq
            self.dismiss_debounce_until = 0.0
            self.latched_state = "CRITICAL"
            self.hold_until = max(self.hold_until, now + HOLD_S)
            self.crit_until = max(self.crit_until, now) + CRIT_HOLD_S
            if not self.mute_buzzer:
                self.buzzer_until = max(self.buzzer_until, now) + BUZZER_HOLD_S
            self.warn_until = max(self.warn_until, now + WARN_HOLD_S)

            audit = {
                "ts_utc": datetime.now(timezone.utc).isoformat(),
                "action": "initiate_emergency",
                "seq": seq,
                "prior_state": prior_state,
                "mute_buzzer": self.mute_buzzer,
            }
            print(
                f"[AUDIT] initiate_emergency seq={seq} prior_state={prior_state} mute_buzzer={self.mute_buzzer}",
                flush=True,
            )
            append_audit_entry(self.audit_path, audit)

    def step(self, now, delta_g):
        self.poll_control(now)

        prev_latched = self.latched_state
        raw_state = classify_raw(delta_g)

        # Brief post-dismiss debounce only suppresses a single lingering tail sample
        if now < self.dismiss_debounce_until and raw_state != "NOMINAL":
            effective_raw = "NOMINAL"
        else:
            effective_raw = raw_state

        if effective_raw == "CRITICAL":
            is_new_critical = prev_latched != "CRITICAL"
            self.latched_state = "CRITICAL"
            self.hold_until = now + HOLD_S
            self.crit_until = now + CRIT_HOLD_S
            self.buzzer_until = now + BUZZER_HOLD_S
            self.warn_until = max(self.warn_until, now + WARN_HOLD_S)

            if is_new_critical:
                # New CRITICAL overrides mute and re-arms operator notification banner
                self.mute_buzzer = False
                self.event_status = "pending"
                write_control_atomic(
                    self.control_path,
                    {"mute_buzzer": False, "event_status": "pending"},
                )
        elif effective_raw == "WARNING":
            is_new_warning = prev_latched == "NOMINAL"
            self.hold_until = max(self.hold_until, now + HOLD_S)
            self.warn_until = now + WARN_HOLD_S
            if CRITICAL_RETRIGGER_ON_WARNING and self.crit_until > now:
                self.crit_until = now + CRIT_HOLD_S
                self.buzzer_until = max(self.buzzer_until, now + BUZZER_HOLD_S)
            if self.crit_until <= now:
                self.latched_state = "WARNING"

            if is_new_warning and self.event_status != "pending":
                self.event_status = "pending"
                write_control_atomic(self.control_path, {"event_status": "pending"})
        else:
            if now >= self.crit_until:
                if now < self.warn_until or now < self.hold_until:
                    self.latched_state = "WARNING"
                else:
                    self.latched_state = "NOMINAL"
            else:
                self.latched_state = "CRITICAL"

        crit_active = now < self.crit_until
        buzzer_active = (now < self.buzzer_until) and (not self.mute_buzzer)
        warn_active = (now < self.warn_until) and not crit_active
        ok_active = not (crit_active or warn_active or buzzer_active)

        return {
            "raw_state": raw_state,
            "latched_state": self.latched_state,
            "ok": ok_active,
            "warn": warn_active,
            "crit": crit_active,
            "buzzer": buzzer_active,
        }


def main():
    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    ensure_csv_header(LOG_PATH)

    sensor = ADXL355SPI()
    relays = RelayBank(active_high=RELAY_ACTIVE_HIGH)
    rms_buf = deque(maxlen=RMS_WINDOW)
    controller = RelayStateController(control_path=CONTROL_PATH, audit_path=AUDIT_LOG_PATH)
    cnn_worker = CNNInferenceWorker(
        weights_path=CNN_WEIGHTS_PATH,
        status_path=CNN_STATUS_PATH,
        threshold=CNN_THRESHOLD,
        eval_interval_s=CNN_EVAL_INTERVAL_S,
    )

    try:
        id_ok = sensor.init_sensor()
        baseline_samples = []
        for _ in range(100):
            if _STOP:
                break
            gx, gy, gz = sensor.read_xyz_g()
            baseline_samples.append(math.sqrt(gx * gx + gy * gy + gz * gz))
            cnn_worker.push(gz, gx, gy)
            time.sleep(SPI_SAMPLE_PERIOD_S)
        baseline_g = sum(baseline_samples) / max(len(baseline_samples), 1)
        cnn_worker.start()

        sub_idx = 0
        peak_delta_g = 0.0

        with open(LOG_PATH, "a", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)

            while not _STOP:
                loop_start = time.monotonic()
                now = loop_start

                gx, gy, gz = sensor.read_xyz_g()
                cnn_worker.push(gz, gx, gy)

                mag_g = math.sqrt(gx * gx + gy * gy + gz * gz)
                delta_g = abs(mag_g - baseline_g)
                if delta_g > peak_delta_g:
                    peak_delta_g = delta_g
                sub_idx += 1

                if sub_idx >= CSV_DOWNSAMPLE:
                    sub_idx = 0
                    step_delta_g = peak_delta_g
                    peak_delta_g = 0.0

                    rms_buf.append(step_delta_g * step_delta_g)
                    rms_g = math.sqrt(sum(rms_buf) / len(rms_buf))

                    decision = controller.step(now, step_delta_g)

                    relays.apply_outputs(
                        ok=decision["ok"],
                        warn=decision["warn"],
                        crit=decision["crit"],
                        buzzer=decision["buzzer"],
                    )

                    utc_dt = datetime.now(timezone.utc)
                    local_dt = datetime.now().astimezone()
                    ts_val = time.time()
                    gate_status = "PASS" if decision["raw_state"] == "NOMINAL" else "GATED"

                    row = [
                        f"{ts_val:.3f}",
                        utc_dt.isoformat(timespec="milliseconds"),
                        local_dt.isoformat(timespec="milliseconds"),
                        int(id_ok),
                        f"{gx:.6f}",
                        f"{gy:.6f}",
                        f"{gz:.6f}",
                        f"{mag_g:.6f}",
                        f"{step_delta_g:.6f}",
                        f"{rms_g:.6f}",
                        gate_status,
                        decision["latched_state"],
                        int(relays.warn_state),
                        int(relays.crit_state),
                        int(relays.buzzer_state),
                        int(relays.ok_state),
                    ]
                    writer.writerow(row)
                    f.flush()

                    rem_crit = max(0.0, controller.crit_until - now)
                    rem_buz = max(0.0, controller.buzzer_until - now)
                    print(
                        f"state={decision['latched_state']:8s} d={step_delta_g:.4f}g "
                        f"R{WARN_GPIO}={int(relays.warn_state)} "
                        f"R{CRIT_GPIO}={int(relays.crit_state)} "
                        f"B{BUZZER_GPIO}={int(relays.buzzer_state)} "
                        f"G{OK_GPIO}={int(relays.ok_state)} "
                        f"crit_rem={rem_crit:.0f}s buz_rem={rem_buz:.0f}s",
                        flush=True,
                    )

                elapsed = time.monotonic() - loop_start
                sleep_s = SPI_SAMPLE_PERIOD_S - elapsed
                if sleep_s > 0:
                    time.sleep(sleep_s)
    finally:
        cnn_worker.stop()
        relays.close()
        sensor.close()
        print("Relays OFF and SPI closed.", flush=True)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(0)
