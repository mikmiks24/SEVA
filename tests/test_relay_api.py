"""Fixture and edge-case tests for the SEVA relay telemetry backend."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.relay_api import CSV_COLUMNS, FIXTURE_CSV_PATH, create_app

HEADER = ",".join(CSV_COLUMNS)


def make_csv_row(
    ts: float,
    *,
    utc_iso: str = "2026-12-20T16:00:00.000+00:00",
    local_iso: str = "2026-12-21T00:00:00.000+08:00",
    id_ok: int = 1,
    gx: float = 0.002,
    gy: float = -0.001,
    gz: float = 1.001,
    mag_g: float = 1.001,
    delta_g: float = 0.001,
    rms_g: float = 0.004,
    gate_status: str = "GATED",
    state: str = "NOMINAL",
    relay_warn_27: int = 0,
    relay_crit_22: int = 0,
    relay_buzzer_17: int = 0,
    relay_ok_23: int = 1,
) -> str:
    return (
        f"{ts:.3f},{utc_iso},{local_iso},"
        f"{id_ok},{gx:.3f},{gy:.3f},{gz:.3f},{mag_g:.3f},{delta_g:.3f},{rms_g:.3f},"
        f"{gate_status},{state},{relay_warn_27},{relay_crit_22},{relay_buzzer_17},{relay_ok_23}"
    )


class RelayApiTests(unittest.TestCase):
    def test_fixture_fallback_contract_and_active_low_relays(self) -> None:
        env = {k: v for k, v in os.environ.items() if k != "SEVA_RELAY_LOG_PATH"}
        env.pop("SEVA_TOWER_WIRED", None)
        with patch.dict(os.environ, env, clear=True):
            app = create_app(now_fn=lambda: 1797782798.0)
            client = TestClient(app)

            latest = client.get("/api/relay/latest")
            self.assertEqual(latest.status_code, 200)
            data = latest.json()

            self.assertEqual(data["source"], "fixture")
            self.assertTrue(data["has_data"])
            self.assertFalse(data["tower_wired"])
            self.assertFalse(data["relay_active_high"])
            self.assertEqual(data["gpio_pins"], {"warn_27": 27, "crit_22": 22, "buzzer_17": 17, "ok_23": 23})
            self.assertEqual(data["thresholds"]["rms_gate_g"], 0.015)
            self.assertEqual(data["thresholds"]["rms_window_samples"], 20)
            self.assertEqual(data["thresholds"]["warn_delta_g"], 0.08)
            self.assertEqual(data["thresholds"]["crit_delta_g"], 0.20)
            self.assertEqual(data["thresholds"]["hold_s"], 3.0)
            self.assertEqual(data["thresholds"]["stale_after_s"], 2.0)

            # Fixture ends on a WARN row (0.5s before 1797782798.0)
            self.assertFalse(data["stale"])
            self.assertFalse(data["offline"])
            self.assertEqual(data["connectivity_status"], "online")
            self.assertEqual(data["state"], "WARN")
            self.assertEqual(data["gate_status"], "PASS")
            # Active-low physical GPIO levels: WARN=0 (LOW active), others=1 (HIGH off)
            self.assertEqual(data["gpio_levels"], {"warn_27": 0, "crit_22": 1, "buzzer_17": 1, "ok_23": 1})
            self.assertEqual(data["relays"], {"warn_27": True, "crit_22": False, "buzzer_17": False, "ok_23": False})
            self.assertTrue(data["alarm_active"])
            self.assertEqual(data["alarm_badge"], "Bench / Pending Shake Verification")

            history = client.get("/api/relay/history?limit=50&order=asc")
            self.assertEqual(history.status_code, 200)
            hdata = history.json()
            self.assertEqual(hdata["source"], "fixture")
            self.assertEqual(hdata["count"], 12)
            states = {item["state"] for item in hdata["items"]}
            gates = {item["gate_status"] for item in hdata["items"]}
            self.assertEqual(states, {"NOMINAL", "WARN", "CRIT"})
            self.assertEqual(gates, {"GATED", "PASS"})

            crit_items = [item for item in hdata["items"] if item["state"] == "CRIT"]
            self.assertTrue(crit_items)
            self.assertTrue(crit_items[0]["relays"]["crit_22"])
            self.assertTrue(crit_items[0]["relays"]["buzzer_17"])
            self.assertFalse(crit_items[0]["relays"]["ok_23"])
            self.assertEqual(crit_items[0]["alarm_badge"], "Bench / Pending Shake Verification")

            nominal_items = [item for item in hdata["items"] if item["state"] == "NOMINAL"]
            self.assertTrue(nominal_items)
            self.assertTrue(nominal_items[0]["relays"]["ok_23"])
            self.assertEqual(nominal_items[0]["gpio_levels"]["ok_23"], 0)
            self.assertFalse(nominal_items[0]["alarm_active"])
            self.assertIsNone(nominal_items[0]["alarm_badge"])

    def test_monotonic_ts_uses_utc_iso_for_age_and_nominal_relays(self) -> None:
        # Matches real seva_relay_monitor.py output from pi4-test1
        with tempfile.TemporaryDirectory() as tmpdir:
            log_path = Path(tmpdir) / "seva_relay_log.csv"
            # 2026-12-20T16:20:12.336+00:00 == 1797783612.336 epoch seconds
            sample_row = (
                "19622.660,2026-12-20T16:20:12.336+00:00,2026-12-21T00:20:12.336+08:00,"
                "1,0.02604,0.00661,1.01654,1.01689,0.00754,0.00306,GATED,NOMINAL,0,0,0,1"
            )
            log_path.write_text(HEADER + "\n" + sample_row + "\n", encoding="utf-8")

            # 0.4s after sample utc_iso -> must be online, not stale!
            app = create_app(now_fn=lambda: 1797783612.736)
            client = TestClient(app)
            with patch.dict(os.environ, {"SEVA_RELAY_LOG_PATH": str(log_path)}):
                res = client.get("/api/relay/latest").json()
                self.assertFalse(res["stale"])
                self.assertFalse(res["offline"])
                self.assertEqual(res["connectivity_status"], "online")
                self.assertEqual(res["effective_state"], "NOMINAL")
                self.assertAlmostEqual(res["age_s"], 0.4, places=3)
                self.assertEqual(res["relays"], {"warn_27": False, "crit_22": False, "buzzer_17": False, "ok_23": True})
                self.assertEqual(res["gpio_levels"], {"warn_27": 1, "crit_22": 1, "buzzer_17": 1, "ok_23": 0})

    def test_stale_and_offline_conditions(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            log_path = Path(tmpdir) / "relay.csv"
            base_ts = 1797782400.0
            now = [base_ts + 0.5]

            app = create_app(now_fn=lambda: now[0])
            client = TestClient(app)

            with patch.dict(os.environ, {"SEVA_RELAY_LOG_PATH": str(log_path)}):
                # 1. Missing file -> offline & stale cleanly
                res_missing = client.get("/api/relay/latest").json()
                self.assertEqual(res_missing["source"], "live")
                self.assertFalse(res_missing["has_data"])
                self.assertFalse(res_missing["file_exists"])
                self.assertTrue(res_missing["stale"])
                self.assertTrue(res_missing["offline"])
                self.assertFalse(res_missing["tower_wired"])
                self.assertEqual(res_missing["effective_state"], "OFFLINE")

                # 2. Fresh NOMINAL row (age = 0.5s) -> online
                log_path.write_text(
                    HEADER + "\n" + make_csv_row(base_ts, id_ok=1, state="NOMINAL") + "\n",
                    encoding="utf-8",
                )
                res_ok = client.get("/api/relay/latest").json()
                self.assertTrue(res_ok["has_data"])
                self.assertFalse(res_ok["stale"])
                self.assertFalse(res_ok["offline"])
                self.assertEqual(res_ok["connectivity_status"], "online")
                self.assertEqual(res_ok["effective_state"], "NOMINAL")
                self.assertIsNone(res_ok["alarm_badge"])

                # 3. Age > 2.0s -> stale and offline
                now[0] = base_ts + 2.1
                res_stale = client.get("/api/relay/latest").json()
                self.assertTrue(res_stale["stale"])
                self.assertTrue(res_stale["offline"])
                self.assertEqual(res_stale["connectivity_status"], "stale")
                self.assertEqual(res_stale["effective_state"], "STALE")
                self.assertAlmostEqual(res_stale["age_s"], 2.1, places=3)

                # 4. id_ok != 1 even when fresh -> offline
                now[0] = base_ts + 2.7
                with log_path.open("a", encoding="utf-8") as fh:
                    fh.write(make_csv_row(base_ts + 2.6, id_ok=0, state="NOMINAL") + "\n")
                res_bad_id = client.get("/api/relay/latest").json()
                self.assertFalse(res_bad_id["stale"])
                self.assertTrue(res_bad_id["offline"])
                self.assertEqual(res_bad_id["connectivity_status"], "offline")
                self.assertEqual(res_bad_id["effective_state"], "OFFLINE")

    def test_partial_trailing_csv_line_is_ignored_until_completed(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            log_path = Path(tmpdir) / "relay.csv"
            app = create_app(now_fn=lambda: 2005.0)
            client = TestClient(app)

            row1 = make_csv_row(2004.0, delta_g=0.005, rms_g=0.004, gate_status="GATED", state="NOMINAL")
            row2 = make_csv_row(
                2004.5,
                delta_g=0.220,
                rms_g=0.095,
                gate_status="PASS",
                state="CRIT",
                relay_warn_27=0,
                relay_crit_22=1,
                relay_buzzer_17=1,
                relay_ok_23=0,
            )
            split_idx = len(row2) // 2

            with patch.dict(os.environ, {"SEVA_RELAY_LOG_PATH": str(log_path)}):
                log_path.write_text(HEADER + "\n" + row1 + "\n" + row2[:split_idx], encoding="utf-8")
                first_poll = client.get("/api/relay/latest").json()
                self.assertEqual(first_poll["ts"], 2004.0)
                self.assertEqual(first_poll["state"], "NOMINAL")

                log_path.write_text(HEADER + "\n" + row1 + "\n" + row2[:-1], encoding="utf-8")
                second_poll = client.get("/api/relay/latest").json()
                self.assertEqual(second_poll["ts"], 2004.0)

                with log_path.open("a", encoding="utf-8") as fh:
                    fh.write(row2[-1:] + "\n")
                third_poll = client.get("/api/relay/latest").json()
                self.assertEqual(third_poll["ts"], 2004.5)
                self.assertEqual(third_poll["state"], "CRIT")
                self.assertTrue(third_poll["relays"]["crit_22"])
                self.assertTrue(third_poll["relays"]["buzzer_17"])
                self.assertEqual(third_poll["alarm_badge"], "Bench / Pending Shake Verification")

                history = client.get("/api/relay/history?order=asc").json()
                self.assertEqual(history["count"], 2)

    def test_file_truncation_and_rotation(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            log_path = Path(tmpdir) / "relay.csv"
            rotated_tmp = Path(tmpdir) / "relay.csv.new"
            app = create_app(now_fn=lambda: 3010.0)
            client = TestClient(app)

            with patch.dict(os.environ, {"SEVA_RELAY_LOG_PATH": str(log_path)}):
                rows = [
                    make_csv_row(3001.0, state="NOMINAL"),
                    make_csv_row(3002.0, state="NOMINAL"),
                    make_csv_row(3003.0, state="WARN", relay_warn_27=1, relay_ok_23=0),
                ]
                log_path.write_text(HEADER + "\n" + "\n".join(rows) + "\n", encoding="utf-8")
                res1 = client.get("/api/relay/history").json()
                self.assertEqual(res1["count"], 3)

                truncated_row = make_csv_row(3009.0, delta_g=0.012, rms_g=0.019, gate_status="PASS", state="NOMINAL")
                log_path.write_text(HEADER + "\n" + truncated_row + "\n", encoding="utf-8")
                res_trunc = client.get("/api/relay/history").json()
                self.assertEqual(res_trunc["count"], 1)
                self.assertEqual(res_trunc["items"][0]["ts"], 3009.0)

                rotated_rows = [
                    make_csv_row(3009.2, state="NOMINAL"),
                    make_csv_row(3009.4, state="NOMINAL"),
                    make_csv_row(3009.6, state="WARN", relay_warn_27=1, relay_ok_23=0),
                    make_csv_row(3009.8, delta_g=0.250, rms_g=0.110, gate_status="PASS", state="CRIT", relay_crit_22=1, relay_buzzer_17=1, relay_ok_23=0),
                ]
                rotated_tmp.write_text(HEADER + "\n" + "\n".join(rotated_rows) + "\n", encoding="utf-8")
                os.replace(rotated_tmp, log_path)

                res_rot = client.get("/api/relay/history?order=asc").json()
                self.assertEqual(res_rot["count"], 4)
                self.assertEqual(res_rot["items"][0]["ts"], 3009.2)
                self.assertEqual(res_rot["items"][-1]["ts"], 3009.8)
                self.assertEqual(res_rot["items"][-1]["state"], "CRIT")

    def test_dataset_isolation_and_dashboard_routes(self) -> None:
        backend_src = Path(__file__).resolve().parent.parent / "backend" / "relay_api.py"
        text = backend_src.read_text(encoding="utf-8")
        self.assertNotIn("import seva_dataset", text)
        self.assertNotIn("from seva_dataset", text)
        self.assertNotIn("train_1d_cnn", text)
        self.assertTrue(FIXTURE_CSV_PATH.is_file())

        client = TestClient(create_app())
        self.assertEqual(client.get("/").status_code, 200)
        self.assertEqual(client.get("/styles.css").status_code, 200)
        self.assertEqual(client.get("/app.js").status_code, 200)
        self.assertEqual(client.get("/train_1d_cnn.py").status_code, 404)
        self.assertEqual(client.get("/seva_dataset/metadata.csv").status_code, 404)


if __name__ == "__main__":
    unittest.main()
