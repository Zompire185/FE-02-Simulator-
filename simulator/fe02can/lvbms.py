"""Reader for the LV battery BMS serial logs (branch lv-bms-logs).

A recording is a folder ``<YYYYMMDDTHHMMSSZ>_run`` written by the serial logger on the pit
laptop (same machine as the on-car CAN logger, so the clocks agree):

    meta.json                 port, baud, start/end, frame count, summary
    events.csv                connect / identify ("BMSLV") / serial errors
    part-NNNN.frames.csv.gz   one row per parsed BMS print-out (timestamps in UTC):
                              cell_1..8_V, temperature_1..32_C, current_A, balance_mask,
                              adc_raw/average/samples_25..32, faults
    part-NNNN.raw.log.gz      the raw serial text; its "cell: ... total: 29.33V SOC: 55.57%
                              current: 0.78A" summary lines are the only place SOC appears
    part-NNNN.*.open          last part of a recording that was not closed (may be empty)

The BMS prints each measurement cycle many times (~20 identical rows ~1.5 s apart), so rows
are de-duplicated. Temperature channels 25-32 are not real sensors on 14/11/2026 (100 degC
with ADC ~3 = open, or constant values) and channels reading exactly 100 degC are treated as
open; see ``VALID_TEMPS``.
"""
from __future__ import annotations

import gzip
import io
import json
import re
from pathlib import Path

import numpy as np
import pandas as pd

N_CELLS = 8
# Pack (team, 15/11/2026): 8S12P Samsung INR21700-40T (4.0 Ah nominal per cell)
N_PARALLEL = 12
CELL_AH = 4.0
CAPACITY_AH = N_PARALLEL * CELL_AH          # 48 Ah
NOMINAL_V = N_CELLS * 3.6                   # 28.8 V -> ~1.38 kWh
CURRENT_OFFSET_A = 0.78                     # idle reading = 5 ADC counts (0.15625 A/count)
# Firmware on the BMS (team): Firmware/fixed/BMS_LV_v0 in firmware/LV_Dashboard_fix.zip -
# per-channel fault timers, overV > 4.20 V / underV < 3.00 V (latching, D2), overT 60 degC on
# sensors 1-24 (latching), underT reported only.
VALID_TEMPS = list(range(1, 25))          # sensors 25-32: not connected / not plausible
OPEN_SENSOR_C = 100.0                      # value the BMS prints for an open sensor
SETTLE_S = 15.0                            # temperature filter settling after start

_SUMMARY = re.compile(r"^(\S+)\tcell:.*?total:\s*([\d.]+)V\s+SOC:\s*([\d.]+)%\s+current:\s*(-?[\d.]+)A")


def _open(path: Path) -> io.TextIOBase:
    if path.stat().st_size == 0:
        return io.StringIO("")
    if path.name.endswith(".gz"):
        return io.TextIOWrapper(gzip.open(path), errors="replace")
    return open(path, errors="replace")


def read_run(folder: Path) -> tuple[pd.DataFrame, dict]:
    """One recording -> (samples, meta). Samples: t (epoch s, UTC), cell_1..8_V, pack_V,
    cell_min_V, cell_max_V, cell_spread_mV, current_A, temp_max_C, temp_min_C, temp_1..24_C,
    balance_mask, faults, soc_pct (from the raw log, nearest previous print-out)."""
    folder = Path(folder)
    meta = json.loads((folder / "meta.json").read_text()) if (folder / "meta.json").exists() else {}
    parts = []
    for f in sorted(folder.glob("part-*.frames.csv*")):
        fh = _open(f)
        txt = fh.read()
        if txt.strip():
            parts.append(pd.read_csv(io.StringIO(txt), dtype=str))
    if not parts:
        return pd.DataFrame(), meta
    df = pd.concat(parts, ignore_index=True)
    cells = [f"cell_{i}_V" for i in range(1, N_CELLS + 1)]
    temps = [f"temperature_{i}_C" for i in VALID_TEMPS]
    for c in cells + temps + ["current_A"]:
        df[c] = pd.to_numeric(df[c], errors="coerce")
    ts = pd.to_datetime(df.timestamp_utc, utc=True)
    df["t"] = (ts - pd.Timestamp("1970-01-01", tz="UTC")).dt.total_seconds()
    key = cells + temps + ["current_A", "balance_mask", "faults"]
    df = df.sort_values("t")
    sig = pd.util.hash_pandas_object(df[key].astype(str), index=False).to_numpy()
    df = df[np.r_[True, sig[1:] != sig[:-1]]]                   # drop repeated print-outs

    out = pd.DataFrame({"t": df.t.to_numpy()})
    for i, c in enumerate(cells, 1):
        out[f"cell_{i}_V"] = df[c].to_numpy()
    cv = df[cells].to_numpy()
    out["pack_V"] = cv.sum(axis=1)
    out["cell_min_V"] = cv.min(axis=1)
    out["cell_max_V"] = cv.max(axis=1)
    out["cell_spread_mV"] = (cv.max(axis=1) - cv.min(axis=1)) * 1000
    out["current_A"] = df.current_A.to_numpy()
    tv = df[temps].to_numpy().astype(float)
    tv[tv >= OPEN_SENSOR_C] = np.nan
    # After every BMS (re)start the temperature filter begins at ~78 degC and decays over a few
    # seconds on all sensors at once. Restarts = start of the recording, or every sensor jumping
    # up by > 30 degC between two samples. Temperatures in the SETTLE_S seconds after are dropped.
    t = df.t.to_numpy()
    tmin = np.nanmin(np.where(np.isnan(tv), np.inf, tv), axis=1)
    jump = np.r_[False, (tmin[1:] - tmin[:-1]) > 30]
    restarts = np.r_[t[0], t[jump]]
    for r0 in restarts:
        tv[(t >= r0) & (t < r0 + SETTLE_S)] = np.nan
    meta["bms_restarts_utc"] = [pd.Timestamp(x, unit="s", tz="UTC").isoformat() for x in restarts[1:]]
    out["temp_max_C"] = np.nanmax(np.where(np.isnan(tv), -np.inf, tv), axis=1)
    out.loc[~np.isfinite(out.temp_max_C), "temp_max_C"] = np.nan
    out["temp_min_C"] = np.nanmin(np.where(np.isnan(tv), np.inf, tv), axis=1)
    out.loc[~np.isfinite(out.temp_min_C), "temp_min_C"] = np.nan
    for i, c in zip(VALID_TEMPS, temps):
        out[f"temp_{i}_C"] = tv[:, VALID_TEMPS.index(i)]
    out["balance_mask"] = df.balance_mask.to_numpy()
    out["faults"] = df.faults.fillna("").to_numpy()

    # SOC from the raw serial summary lines
    soc = []
    for f in sorted(folder.glob("part-*.raw.log*")):
        for line in _open(f):
            m = _SUMMARY.match(line)
            if m:
                soc.append((pd.Timestamp(m.group(1)).timestamp(), float(m.group(3))))
    if soc:
        s = pd.DataFrame(soc, columns=["t", "soc_pct"]).sort_values("t").drop_duplicates("t")
        out = pd.merge_asof(out.sort_values("t"), s, on="t", direction="backward", tolerance=5.0)
    else:
        out["soc_pct"] = np.nan
    # charge drawn since the start of the recording (coulomb counting, gaps > 10 s not bridged)
    dt = np.r_[0.0, np.diff(out.t.to_numpy())]
    dt[dt > 10] = 0
    out["ah_used"] = np.cumsum(out.current_A.to_numpy() * dt) / 3600
    out["bms_restart"] = np.isin(np.round(out.t.to_numpy(), 3), np.round(restarts[1:], 3)).astype(np.uint8)
    out.insert(1, "recording", folder.name)
    return out.reset_index(drop=True), meta


def load_days(root: Path) -> dict[str, pd.DataFrame]:
    """Every *_run folder under ``root`` -> {YYYY-MM-DD (CET): samples}."""
    frames = []
    for d in sorted(Path(root).rglob("*_run")):
        if d.is_dir():
            df, _ = read_run(d)
            if len(df):
                frames.append(df)
    if not frames:
        return {}
    allf = pd.concat(frames).sort_values("t").drop_duplicates("t").reset_index(drop=True)
    # day-level coulomb count across recordings (per-recording counters restart at 0)
    dt = np.r_[0.0, np.diff(allf.t.to_numpy())]
    dt[dt > 10] = 0
    allf["ah_used"] = np.cumsum(allf.current_A.to_numpy() * dt) / 3600
    allf["capacity_used_pct"] = 100 * allf.ah_used / CAPACITY_AH
    local = pd.to_datetime(allf.t, unit="s", utc=True).dt.tz_convert("Europe/Rome")
    allf.insert(1, "time_local", local.dt.strftime("%Y-%m-%d %H:%M:%S"))
    days = local.dt.strftime("%Y-%m-%d")
    return {d: g.reset_index(drop=True) for d, g in allf.groupby(days)}
