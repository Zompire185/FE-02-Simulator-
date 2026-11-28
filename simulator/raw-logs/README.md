# Raw logs from FE-02-Data-Analysis

One copy of every unique file on the raw-log branches of `Zompire185/FE-02-Data-Analysis`,
in a folder named after the branch it came from. Files were compared by content (git blob hash),
so a file that exists on several branches, or already exists elsewhere in `simulator/`, is stored once.

| Folder | Source branch (identical twin) | Content |
|---|---|---|
| `main/` | `main` | Pit-side telemetry CAN logs 2026-11-08, pit + vehicle logs 2026-11-14 |
| `can-logs-vehicle/` | `can-logs-vehicle` (= `Raw-data`) | On-car CAN logger, 2026-11-08 |
| `firmware/` | `firmware` (= `Codes`) | VCU, BMS, PDU, dashboard firmware, CAN Log Decode.pdf |
| `picolog-temperatures/` | `picolog-temperatures` (= `Temps`) | PicoLog TC-08 thermocouple captures |
| `lv-bms-logs/` | `lv-bms-logs` (= `LV-BMS-Logs`) | LV battery BMS serial logs |
| `gopro-telemetry/` | `gopro-telemetry` (= `Dati-Go-Pro-Ricky`) | GoPro telemetry archives |

## Duplicates not copied again

| Skipped | Same file as |
|---|---|
| `README.md` on `can-logs-vehicle`, `firmware`, `picolog-temperatures`, `lv-bms-logs` | `main/README.md` |
| `firmware/FSC-Vehicle-Control-Unit-Code-main.zip` | `firmware/FSC-VCU-2026-11-14.zip.zip` |
| `picolog-temperatures/2026-11-08_*.zip` (11 pit CAN zips) | `main/2026-11-08_*.zip` |
| `gopro-telemetry/2026-11-08/CAN_pit/2026-11-08_*.zip` (11 pit CAN zips) | `main/2026-11-08_*.zip` |
| `gopro-telemetry/2026-11-*/GoPro/gps/*_gps_data.json` (9 files) | `simulator/gopro/` |

`gopro-telemetry/2026-11-08/GoPro/gps/GH020117_gps_data.json` is kept: it is the only GPS export not already in `simulator/gopro/`.
