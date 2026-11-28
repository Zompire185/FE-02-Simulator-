# FE-02-Data-Analysis
Data analysis of the CAN data obtained from tests/runs with the FE-02.

**Results of the 08/11/2026 test day: [REPORT.md](REPORT.md)**. CAN definitions and the firmware bugs found: [docs/CAN_MATRIX.md](docs/CAN_MATRIX.md).

## Branches

| Branch | Content |
|---|---|
| `main` | Pit-side telemetry logs (`2026-11-08_*.zip`) |
| `can-logs-vehicle` | Vehicle-side logger logs (`Log_Vehicle_08_11_26.zip`) |
| `firmware` | Firmware that produced the frames: VCU, BMS, PDU, dashboard, CAN Log Decode.pdf, LV BMS firmware + LV dashboard (`LV_Dashboard_fix.zip`, fixed firmware flashed) |
| `picolog-temperatures` | PicoLog TC-08 thermocouple captures (`*.picolog`), 8 × type K |
| `lv-bms-logs` | LV battery BMS serial logs (zip of `<date>/<id>_run/` folders) |
| this branch | Decoder, analysis scripts, DBC, report |

## Quick start

```bash
pip install -r requirements.txt
./scripts/fetch_data.sh        # unzips all logs + firmware from the branches into ./data (git-ignored)
python3 scripts/analyze.py     # decodes every session -> reports/ (committed) and out/ (CSV, git-ignored)
python3 scripts/temps.py       # PicoLog thermocouples (branch picolog-temperatures)
python3 scripts/fill_test_sheet.py FE_02_Test_sheets_v2.xlsx reports/FE_02_Test_sheets_2026-11-08.xlsx
```

`out/<side>/<session>/` contains `timeseries_10Hz.csv` (every signal on one 10 Hz time base) and one CSV per CAN message with every decoded frame. Open them in Excel, Python or MATLAB.

To analyse a new log, put the session folder (with `all_buses.log` + `session.json`) under `data/vehicle/` or `data/pit/` and re-run `analyze.py`.

## After each test day

1. Push the logs: CAN zips to `main` or `can-logs-vehicle` (each session folder holds `session.json`; vehicle- or pit-side is read from it), PicoLog captures (`.picolog` or `.picolog.tar`) to `picolog-temperatures`. Session folders are named `YYYY-MM-DD_HH-MM-SS`.
2. Decode and analyse:
   ```bash
   ./scripts/fetch_data.sh
   python3 scripts/analyze.py
   ```
   When both a car log and a pit log of the same period exist, `python3 scripts/telemetry_coverage.py` reports how much of the car data reached the pits (`reports/telemetry_coverage_<session>.csv`).
3. Decode the PicoLog temperatures (if any were pushed to `picolog-temperatures`):
   ```bash
   python3 scripts/temps.py
   ```
   This writes `out/temps/<date>.csv` (1 Hz), `reports/temps_runs_<date>.csv` (start/end/max per CAN run) and `reports/figures/temps_<date>.png`.
   Channel names live in `fe02can/picolog.py` (`TC08_CHANNELS`); update them if the sensors are moved.
   LV BMS logs (if pushed to `lv-bms-logs`): `python3 scripts/lvbms.py` writes `out/lvbms/<date>.csv`, `reports/lvbms_runs_<date>.csv` and `reports/figures/lvbms_<date>.png`.
   Wheel torque per run: `python3 scripts/wheel_torque.py` (`reports/wheel_torque_<date>.csv`, also used by the page).
4. Rebuild the telemetry page data. One file per test day is written to `site/data/` (thermocouples included when step 3 was run):
   ```bash
   python3 scripts/build_telemetry_page.py
   ```
5. Republish the page to the **same** artifact, so the shared link keeps working:
   **https://claude.ai/artifact/9gj5x4Hy962bz1drQN9MuW** ("Telemetria FE-02").
   Publish `site/index.html` as the page, with every `site/data/*.json` as a file at `data/<name>.json`.
   From a Claude session, ask: *"Update the Telemetria FE-02 artifact at <link> with the files in site/"*.
   Viewers who already have it open get the new version automatically. The page shows the latest day by default, with a day selector, and `#YYYY-MM-DD` links open a given day.
6. Optionally, fill the team test sheet for the day:
   ```bash
   python3 scripts/fill_test_sheet.py FE_02_Test_sheets_v2.xlsx reports/FE_02_Test_sheets_<date>.xlsx --date <YYYY-MM-DD>
   ```

Run numbers are the same on the page and in the test sheet (`fe02can/runs.py`). Each continuous stretch of data ≥ 20 s is numbered in time order across both loggers. A stretch recorded by both loggers keeps the vehicle-side copy.
Inverter faults, wheel lock-ups and spin are detected automatically for every run.

### Using the decoder from Python

```python
from fe02can.logs import load_session, clean
from fe02can.signals import decode_frames, to_timeseries

s = load_session("data/pit/2026-11-08_15-18-17", side="pit")
frames, stats = clean(s.frames)        # drop simulated telemetry + CAN retransmissions
msgs = decode_frames(frames)           # {"BMS_Fast": DataFrame, "AMK3_ActualValues1": ..., ...}
ts = to_timeseries(msgs, rate_hz=10)   # one wide table
```

### SavvyCAN / cantools

Load `dbc/FE02.dbc` and open `savvycan.csv` from any session. Known limitation: the 0x666 cell voltages are exposed raw, because the BMS encoding wraps around (see the CAN matrix).

## Layout

```
fe02can/logs.py       candump / session.json reader, simulator + retransmission cleaning
fe02can/signals.py    per-ID decoders (source: firmware branch firmware), time-series merge
fe02can/vehicle.py    vehicle parameters (gear 14.5, tyre 185/40-13) -> wheel/vehicle speed, slip, accel
fe02can/analysis.py   pulls, pack resistance, speed calibration, node drop-outs, wheel lock/spin
scripts/analyze.py    batch decode + summaries + figures
scripts/fill_test_sheet.py  fills the team test-sheet workbook from the decoded logs
scripts/build_telemetry_page.py  builds site/ (telemetry page + one data file per test day)
fe02can/runs.py       splits a test day into numbered runs (shared by page and test sheet)
web/telemetry/        telemetry page template
fe02can/picolog.py    PicoLog 6 .picolog reader (TC-08), channel names
scripts/temps.py      thermocouple CSV, per-run table and figure
scripts/telemetry_coverage.py  car log vs pit telemetry, frame by frame
fe02can/lvbms.py      LV battery BMS serial log reader (restarts, open sensors, SOC)
scripts/lvbms.py      LV BMS CSV, per-run table and figure
scripts/wheel_torque.py  torque at each wheel per run (from the AMK torque current)
dbc/FE02.dbc          CAN database
docs/CAN_MATRIX.md    message layout + receiver/transmitter mismatches
reports/              generated tables and figures
```

## GoPro GPS

GoPro telemetry exported to JSON (gopro-telemetry / GoPro Telemetry Extractor: `<clip>_telemetry.json` or `<clip>_gps_data.json`) goes in the `gopro-telemetry` branch (fetched into `data/gopro/`) or in `gopro/` in this branch.
`scripts/build_telemetry_page.py` aligns each clip to the CAN log by fitting the clock offset between GPS speed and front wheel speed (`fe02can/gopro.py`). It then adds GPS speed and a track map to the runs the clip overlaps.
Runs with GPS are also split into laps (`fe02can.gopro.find_laps`, start/finish line on the main straight, crossed northbound). The page's "Confronto giri" section overlays any signal lap by lap, against distance or time in the lap, including Δ time against a reference lap.

## Vehicle simulator

`simulator/FSAE_EV_Simulator.html` is the team's dynamic simulator, with review fixes, a rear-wheel-drive option and an FE-02 setup built from the measured data (menu ⋯ → Setup FE-02). See `simulator/README.md`.
