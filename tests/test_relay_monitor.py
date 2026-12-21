"""Unit and API-integration tests for seva_relay_monitor control handling."""

from __future__ import annotations

import csv
import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.relay_api import create_app
import seva_relay_monitor as mon


def write_monitor_csv_row(
    writer: csv.writer,
    epoch_ts: float,
    delta_g: float,
    decision: dict,
) -> None:
    dt = datetime.fromtimestamp(epoch_ts, tz=timezone.utc)
    writer.writerow(
        [
            f"{epoch_ts:.3f}",
            dt.isoformat(timespec="milliseconds"),
            dt.astimezone().isoformat(timespec="milliseconds"),
            1,
            "0.000000",
            "0.000000",
            "1.000000",
            f"{1.0 + delta_g:.6f}",
            f"{delta_g:.6f}",
            f"{delta_g:.6f}",
            "PASS" if decision["raw_state"] == "NOMINAL" else "GATED",
            decision["latched_state"],
            int(decision["warn"]),
            int(decision["crit"]),
            int(decision["buzzer"]),
            int(decision["ok"]),
        ]
    )


class RelayMonitorControlTests(unittest.TestCase):
    def test_mute_sound_is_audio_only_and_new_critical_overrides_mute(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            ctrl_path = Path(tmpdir) / "seva_control.json"
            audit_path = Path(tmpdir) / "audit.jsonl"
            mon.write_control_atomic(str(ctrl_path), {"mute_buzzer": True, "event_status": "pending"})

            ctrl = mon.RelayStateController(control_path=str(ctrl_path), audit_path=str(audit_path))

            # First CRITICAL overrides mute_buzzer and forces GPIO 17 + GPIO 22 active
            d1 = ctrl.step(10.0, 0.25)
            self.assertEqual(d1["latched_state"], "CRITICAL")
            self.assertTrue(d1["crit"])
            self.assertTrue(d1["buzzer"])
            self.assertFalse(ctrl.mute_buzzer)
            self.assertFalse(mon.read_control_safe(str(ctrl_path))["mute_buzzer"])

            # Operator clicks Mute Sound -> after 0.5s poll, only GPIO 17 turns off; GPIO 22 stays latched!
            mon.write_control_atomic(str(ctrl_path), {"mute_buzzer": True})
            d2 = ctrl.step(10.6, 0.002)
            self.assertEqual(d2["latched_state"], "CRITICAL")
            self.assertTrue(d2["crit"])
            self.assertFalse(d2["buzzer"])
            self.assertFalse(d2["ok"])
            self.assertGreater(ctrl.crit_until, 10.6)

    def test_dismiss_false_alarm_and_initiate_emergency_with_relay_api(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            ctrl_path = Path(tmpdir) / "seva_control.json"
            audit_path = Path(tmpdir) / "audit.jsonl"
            log_path = Path(tmpdir) / "relay.csv"
            mon.ensure_csv_header(str(log_path))

            base_epoch = 1797800000.0
            now_holder = [base_epoch + 0.1]

            app = create_app(now_fn=lambda: now_holder[0])
            client = TestClient(app)

            with patch.dict(
                os.environ,
                {"SEVA_RELAY_LOG_PATH": str(log_path), "SEVA_CONTROL_PATH": str(ctrl_path)},
            ):
                ctrl = mon.RelayStateController(control_path=str(ctrl_path), audit_path=str(audit_path))

                # 1. CRITICAL shaking triggers latch
                d_crit = ctrl.step(10.0, 0.25)
                self.assertEqual(d_crit["latched_state"], "CRITICAL")
                self.assertTrue(d_crit["crit"])
                self.assertTrue(d_crit["buzzer"])

                # 2. Operator clicks Dismiss: False Alarm via FastAPI
                resp_dismiss = client.post("/api/relay/control/dismiss-false-alarm")
                self.assertEqual(resp_dismiss.status_code, 200)
                self.assertEqual(resp_dismiss.json()["control"]["clear_latch_seq"], 1)

                # Monitor polls after 0.5s with quiet motion -> clears latch, zeroes timers, drops GPIO 22
                d_after_dismiss = ctrl.step(10.6, 0.003)
                self.assertEqual(d_after_dismiss["latched_state"], "NOMINAL")
                self.assertFalse(d_after_dismiss["crit"])
                self.assertFalse(d_after_dismiss["buzzer"])
                self.assertTrue(d_after_dismiss["ok"])
                self.assertEqual(ctrl.crit_until, 0.0)
                self.assertEqual(ctrl.buzzer_until, 0.0)
                self.assertEqual(ctrl.hold_until, 0.0)

                with open(log_path, "a", newline="", encoding="utf-8") as f:
                    write_monitor_csv_row(csv.writer(f), base_epoch, 0.003, d_after_dismiss)

                latest_after_dismiss = client.get("/api/relay/latest").json()
                self.assertEqual(latest_after_dismiss["relay_crit_22"], 0)
                self.assertEqual(latest_after_dismiss["relay_ok_23"], 1)
                self.assertFalse(latest_after_dismiss["stale"])

                # Audit entry recorded
                audit_lines = [json.loads(line) for line in audit_path.read_text(encoding="utf-8").splitlines()]
                self.assertEqual(audit_lines[-1]["action"], "dismiss_false_alarm")
                self.assertEqual(audit_lines[-1]["seq"], 1)
                self.assertEqual(audit_lines[-1]["prior_state"], "CRITICAL")
                self.assertGreater(audit_lines[-1]["remaining_hold_s"], 290.0)

                # 3. Single lingering tail within 1.0s debounce is suppressed, real shaking after debounce re-latches
                d_tail = ctrl.step(10.8, 0.25)
                self.assertEqual(d_tail["latched_state"], "NOMINAL")
                d_relatch = ctrl.step(11.7, 0.25)
                self.assertEqual(d_relatch["latched_state"], "CRITICAL")
                self.assertTrue(d_relatch["crit"])

                # Dismiss again so system is NOMINAL before testing Initiate Emergency
                client.post("/api/relay/control/dismiss-false-alarm")
                ctrl.step(12.3, 0.002)
                self.assertEqual(ctrl.latched_state, "NOMINAL")

                # 4. Operator clicks Initiate Emergency via FastAPI (with mute_buzzer=True stays muted!)
                client.post("/api/relay/control/mute-buzzer", json={"muted": True})
                resp_emerg = client.post("/api/relay/control/initiate-emergency")
                self.assertEqual(resp_emerg.status_code, 200)
                self.assertEqual(resp_emerg.json()["control"]["emergency_seq"], 1)

                d_emerg = ctrl.step(12.9, 0.002)
                self.assertEqual(d_emerg["latched_state"], "CRITICAL")
                self.assertTrue(d_emerg["crit"])
                self.assertFalse(d_emerg["buzzer"])  # current sound setting stayed muted
                self.assertFalse(d_emerg["ok"])

                now_holder[0] = base_epoch + 1.1
                with open(log_path, "a", newline="", encoding="utf-8") as f:
                    write_monitor_csv_row(csv.writer(f), base_epoch + 1.0, 0.002, d_emerg)

                latest_after_emerg = client.get("/api/relay/latest").json()
                self.assertEqual(latest_after_emerg["relay_crit_22"], 1)
                self.assertEqual(latest_after_emerg["relay_ok_23"], 0)
                self.assertFalse(latest_after_emerg["stale"])

    def test_corrupt_control_json_does_not_crash_sampling(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            ctrl_path = Path(tmpdir) / "seva_control.json"
            ctrl_path.write_text("{broken json", encoding="utf-8")
            ctrl = mon.RelayStateController(control_path=str(ctrl_path), audit_path=str(Path(tmpdir) / "audit.jsonl"))
            d = ctrl.step(5.0, 0.001)
            self.assertEqual(d["latched_state"], "NOMINAL")
            self.assertTrue(d["ok"])

    def test_numpy_cnn_parity_against_pytorch_ref(self) -> None:
        import numpy as np
        from seva_cnn_infer import DEFAULT_WEIGHTS_PATH, SeismicCNNNumpy

        ref_path = Path(__file__).resolve().parent.parent / "seva_dataset" / "runs" / "cnn1d_hardneg" / "parity_ref" / "ref_logits.npz"
        self.assertTrue(DEFAULT_WEIGHTS_PATH.is_file())
        self.assertTrue(ref_path.is_file())

        model = SeismicCNNNumpy(DEFAULT_WEIGHTS_PATH)
        ref = np.load(ref_path)
        x = ref["x"][:32]
        logits_pt = ref["logits_pt"][:32]
        logits_np = np.array([model.forward_normalized(x[i]) for i in range(len(x))], dtype=np.float32)
        max_diff = float(np.max(np.abs(logits_np - logits_pt)))
        self.assertLess(max_diff, 1e-4)

    def test_cnn_inference_worker_warming_and_ready(self) -> None:
        import numpy as np

        ref_path = Path(__file__).resolve().parent.parent / "seva_dataset" / "runs" / "cnn1d_hardneg" / "parity_ref" / "ref_logits.npz"
        ref = np.load(ref_path)
        # Pick a high-confidence positive and negative window from parity reference
        pos_idx = int(np.where((ref["y"] == 1) & (ref["logits_pt"] > 1.0))[0][0])
        neg_idx = int(np.where((ref["y"] == 0) & (ref["logits_pt"] < -1.0))[0][0])

        with tempfile.TemporaryDirectory() as tmpdir:
            status_path = Path(tmpdir) / "seva_cnn_status.json"
            worker = mon.CNNInferenceWorker(status_path=str(status_path))

            # Warming up before 3000 samples
            for _ in range(10):
                worker.push(1.0, 0.0, 0.0)
            p_warm = worker.evaluate_once()
            self.assertTrue(p_warm["available"])
            self.assertFalse(p_warm["ready"])
            self.assertEqual(p_warm["status"], "warming_up")
            self.assertEqual(p_warm["buffer_samples"], 10)

            # Fill with 3000 positive-pattern samples -> SEISMIC
            pos_win = ref["x"][pos_idx].T  # (3000, 3)
            for row in pos_win:
                worker.push(row[0], row[1], row[2])
            p_pos = worker.evaluate_once()
            self.assertTrue(p_pos["ready"])
            self.assertTrue(p_pos["verified"])
            self.assertEqual(p_pos["label"], "SEISMIC")
            self.assertGreaterEqual(p_pos["prob"], 0.5)

            # Fill with 3000 negative-pattern samples -> NUISANCE
            neg_win = ref["x"][neg_idx].T
            for row in neg_win:
                worker.push(row[0], row[1], row[2])
            p_neg = worker.evaluate_once()
            self.assertTrue(p_neg["ready"])
            self.assertFalse(p_neg["verified"])
            self.assertEqual(p_neg["label"], "NUISANCE")
            self.assertLess(p_neg["prob"], 0.5)


if __name__ == "__main__":
    unittest.main()
