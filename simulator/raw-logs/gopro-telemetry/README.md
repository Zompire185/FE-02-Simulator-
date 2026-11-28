# FE-02-Data-Analysis-
Data Analysis of dato obtained from tests/runs with the FE-02 

## Layout

One folder per test day (`YYYY-MM-DD/`). `CAN_pit/` holds the pit-side CAN logs, the same files as on `main`/`Raw-data`; `GoPro/` holds the camera telemetry.

## GoPro (HERO8) telemetry

| Clip | Day | Time (CET) | CAN run |
|---|---|---|---|
| GH010113 | 08/11 | 12:10–12:18 | none (car stationary) |
| GH020113 | 08/11 | 12:18–12:27 | run 8 |
| GH030113 | 08/11 | 12:27–12:35 | runs 9, 10 |
| GH010115 | 08/11 | 13:07–13:08 | start of run 11 (car stationary) |
| GH010116 | 08/11 | 15:44–15:48 | run 19 |
| GH010117 (+ GH020117) | 08/11 | 15:53–16:04 | run 20 (GH020117 = 2nd chapter, 16:02–16:04; the merged export covers both) |
| GH010118 | 14/11 | 12:14–12:16 | end of run 6 |
| GH010119 | 14/11 | 12:17–12:23 | run 7 |
| GH010120 | 14/11 | 12:31–12:35 | run 8 (rear-left gearbox seizure) |

* `<day>/GoPro/gps/<clip>_gps_data.json`: GPS only (GPS5, about 18 Hz), exported with gopro-telemetry. The analysis repo reads these.
* `<day>/GoPro/telemetry/`: full telemetry (GPS + accelerometer + gyro at about 200 Hz), compressed. GH010117 is the merged export of the clip's chapters.

New clips: add `<clip>_gps_data.json` to `<YYYY-MM-DD>/GoPro/gps/`. `scripts/fetch_data.sh` in the analysis branch picks them up, aligns them to the CAN log and adds them to the telemetry page.
