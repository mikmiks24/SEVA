# SEVA Dashboard & Sensor Run Guide

Complete step-by-step instructions to run SEVA locally on your laptop (fixture mode), deploy and run live on `pi4-test1.local`, and run the test suite.

---

## 1. Run Locally on Windows Laptop (Sample Fixture Mode)

Use this when `pi4-test1` is not connected. From `d:\PD1\SEVA` in PowerShell:

```powershell
.\.venv\Scripts\python.exe -m uvicorn backend.relay_api:app --host 127.0.0.1 --port 8000 --reload
```

Open **http://127.0.0.1:8000/** in your browser.
- With `SEVA_RELAY_LOG_PATH` unset, the backend automatically reads `backend/fixtures/relay_telemetry_sample.csv`.

---

## 2. Deploy Files to `pi4-test1.local`

Run these from Windows PowerShell inside `d:\PD1\SEVA`:

```powershell
# 1. Sensor monitor + pure-NumPy 1D CNN model files
scp seva_relay_monitor.py seva_cnn_infer.py seva_cnn_hardneg_np.npz sepanx@pi4-test1.local:/home/sepanx/

# 2. Dashboard frontend files
ssh sepanx@pi4-test1.local "mkdir -p ~/seva_dashboard"
scp index.html styles.css app.js settings.css settings.js dashboard-icon.svg settings-icon.svg sepanx@pi4-test1.local:~/seva_dashboard/

# 3. Backend API + vendored Chart.js
scp -r backend vendor sepanx@pi4-test1.local:~/seva_dashboard/
```

---

## 3. One-Time Virtual Environment Setup on `pi4-test1.local`

Only needed once if `~/seva_dashboard/.venv` has not been created yet:

```bash
ssh sepanx@pi4-test1.local
cd ~/seva_dashboard
python3 -m venv .venv
.venv/bin/pip install -r backend/requirements.txt
```

---

## 4. Start (or Restart) Live Monitoring & Dashboard on `pi4-test1.local`

SSH into `pi4-test1.local` (`ssh sepanx@pi4-test1.local`):

```bash
# Stop any older instances so GPIO pins and port 8000 are free
pkill -f seva_relay_monitor.py || true
pkill -f "uvicorn backend.relay_api:app" || true
sleep 1

# Optional: reset previous control state to pending before starting
rm -f /home/sepanx/seva_control.json

# 1. Start the ADXL355 sensor monitor + background CNN verification in background
nohup python3 /home/sepanx/seva_relay_monitor.py > ~/seva_relay_monitor.log 2>&1 &

# 2. Start the FastAPI dashboard server
cd ~/seva_dashboard
export SEVA_RELAY_LOG_PATH="/home/sepanx/seva_relay_log.csv"
export SEVA_CONTROL_PATH="/home/sepanx/seva_control.json"
export SEVA_CNN_STATUS_PATH="/home/sepanx/seva_cnn_status.json"
.venv/bin/python -m uvicorn backend.relay_api:app --host 0.0.0.0 --port 8000
```

*(Optional)* If a physical relay tower is wired later, also run `export SEVA_TOWER_WIRED="true"` before starting `uvicorn` (defaults to `false`).

### Open in Browser
On your laptop, open **http://pi4-test1.local:8000/** *(not `http://0.0.0.0:8000/`)*.
After updating frontend files, press **`Ctrl + Shift + R`** to hard-reload.

---

## 4A. How to Restart Everything Cleanly

### On `pi4-test1.local` (Full Restart: Sensor Monitor + Dashboard)
1. If `uvicorn` is currently running in your SSH terminal, press **`Ctrl + C`** to stop it (or run `pkill` from a second SSH terminal).
2. Stop the sensor monitor and wait 1 second so GPIO pins and port `8000` are released cleanly:
   ```bash
   pkill -f seva_relay_monitor.py || true
   pkill -f "uvicorn backend.relay_api:app" || true
   sleep 1
   ```
3. *(Optional)* Reset pending alert/mute/drill state or old logs before starting:
   ```bash
   rm -f /home/sepanx/seva_control.json /home/sepanx/seva_cnn_status.json
   ```
4. Start both services again:
   ```bash
   nohup python3 /home/sepanx/seva_relay_monitor.py > ~/seva_relay_monitor.log 2>&1 &
   cd ~/seva_dashboard
   export SEVA_RELAY_LOG_PATH="/home/sepanx/seva_relay_log.csv"
   export SEVA_CONTROL_PATH="/home/sepanx/seva_control.json"
   export SEVA_CNN_STATUS_PATH="/home/sepanx/seva_cnn_status.json"
   .venv/bin/python -m uvicorn backend.relay_api:app --host 0.0.0.0 --port 8000
   ```
5. Hard-reload **http://pi4-test1.local:8000/** (`Ctrl + Shift + R`).

### On `pi4-test1.local` (Restart Only the Dashboard / Backend)
Use this when you only updated `index.html`, `styles.css`, `app.js`, or `backend/relay_api.py` and do **not** want to interrupt the sensor monitor:
1. Press **`Ctrl + C`** in the terminal running `uvicorn` (or run `pkill -f "uvicorn backend.relay_api:app" || true`).
2. Restart `uvicorn` from `~/seva_dashboard`:
   ```bash
   cd ~/seva_dashboard
   export SEVA_RELAY_LOG_PATH="/home/sepanx/seva_relay_log.csv"
   export SEVA_CONTROL_PATH="/home/sepanx/seva_control.json"
   export SEVA_CNN_STATUS_PATH="/home/sepanx/seva_cnn_status.json"
   .venv/bin/python -m uvicorn backend.relay_api:app --host 0.0.0.0 --port 8000
   ```
3. Hard-reload your browser (`Ctrl + Shift + R`).

### On Windows Laptop (Fixture Mode)
1. Press **`Ctrl + C`** in the PowerShell terminal running `uvicorn`.
2. Re-run:
   ```powershell
   .\.venv\Scripts\python.exe -m uvicorn backend.relay_api:app --host 127.0.0.1 --port 8000 --reload
   ```
*(Note: With `--reload`, Python backend changes restart automatically; for HTML/CSS/JS changes just hard-reload the browser with `Ctrl + Shift + R`.)*

---

## 5. How to Verify Everything Is Live & Working

### On the Dashboard
- **Overview & Sensor Status:** Badge shows **`Online · NOMINAL · GATED`** (green), `Online Sensors: 1`, `Offline Sensors: 0`, and `Last Transmission` ticks forward.
- **Activity Graph:** Shows the live acceleration trace (no per-sample dots; hover for millisecond details; footer reads `Live sensor stream · Primary unit`).
- **Map Controls:** Click the **Fullscreen** button (top-right of map) or the **Home** button (below `+`/`-`), or press the **`Home`** keyboard key to recenter on the monitored buildings.
- **Event Controls:**
  - **`Mute Sound`** / **`Unmute Sound`**: toggles siren audio only (never clears active critical alerts).
  - When a `WARN` or `CRITICAL` event triggers, a notification banner appears at the top (`CRITICAL MOTION DETECTED` / `ELEVATED MOTION DETECTED`). Click the banner to choose **`Dismiss: False Alarm`** or **`Initiate Emergency`** and confirm on the second prompt.

### Quick Terminal Checks on `pi4-test1.local`
```bash
# Confirm both processes are running
pgrep -af "seva_relay_monitor|uvicorn"

# Confirm live 20 Hz CSV rows are appending
tail -n 3 /home/sepanx/seva_relay_log.csv

# Inspect monitor stdout / audit messages
tail -n 20 ~/seva_relay_monitor.log

# Inspect live JSON payload from FastAPI
curl -s http://127.0.0.1:8000/api/relay/latest
```

---

## 6. Run Automated Tests (Windows Laptop)

From `d:\PD1\SEVA` in PowerShell:

```powershell
.\.venv\Scripts\python.exe -m unittest -v tests/test_relay_api.py tests/test_relay_monitor.py
node --check app.js
```
