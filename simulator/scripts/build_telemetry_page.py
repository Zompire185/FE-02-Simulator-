#!/usr/bin/env python3
"""Build the interactive telemetry page (the "Telemetria FE-02" artifact) from decoded data.

    ./scripts/fetch_data.sh && python3 scripts/analyze.py     # decode the logs into out/
    python3 scripts/build_telemetry_page.py                   # -> site/

Output
    site/index.html               page (copied from web/telemetry/index.html)
    site/data/index.json          list of test days with a one-line summary per driving run
    site/data/<YYYY-MM-DD>.json   10 Hz signals + events of every driving run of that day,
                                  plus the PicoLog thermocouples when out/temps/<date>.csv exists
                                  (run scripts/temps.py first) and the LV BMS when
                                  out/lvbms/<date>.csv exists (scripts/lvbms.py)

The page loads data/index.json, then the selected day's file, so each test day is a separate
file (one day is ~1.5-2 MB; a single artifact file may be up to 16 MB).
Publish site/index.html with every site/data/*.json to the same artifact URL (see README).
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from fe02can.runs import day_runs, test_days  # noqa: E402
from fe02can.vehicle import GEAR_RATIO, R_ROLL_M, NM_PER_IQ_RAW, NM_AT_FULL_LIMIT  # noqa: E402
from fe02can.lvbms import CAPACITY_AH as LV_CAPACITY_AH  # noqa: E402
from fe02can import gopro  # noqa: E402

CET = timezone(timedelta(hours=1))


def hms(t: float) -> str:
    return datetime.fromtimestamp(t, CET).strftime("%H:%M:%S")


def series(s: pd.Series, dec: int, lo: float | None = None) -> list:
    s = s.astype(float)
    if lo is not None:
        s = s.where(s > lo)
    return [None if not np.isfinite(v) else round(float(v), dec) for v in s]


def col(ts: pd.DataFrame, name: str) -> pd.Series:
    return ts[name] if name in ts else pd.Series(np.nan, index=ts.index)


TC_KEYS = {"tcAS": "Riduttore Anteriore SX", "tcAD": "Riduttore Anteriore DX",
           "tcPS": "Riduttore Posteriore SX", "tcPD": "Riduttore Posteriore DX",
           "tbS": "Scatola Servizi lato SX", "tbD": "Scatola Servizi lato DX", "tcBrk": "Linea freno post. DX"}


def picolog_on_grid(temps: pd.DataFrame | None, t: pd.Series) -> dict:
    """PicoLog 1 Hz channels interpolated onto the run's 10 Hz time base (no value further
    than 2 s from a real sample)."""
    if temps is None or temps.empty:
        return {}
    w = temps[(temps.t >= t.iloc[0] - 2) & (temps.t <= t.iloc[-1] + 2)]
    if len(w) < 10:
        return {}
    near = np.abs(w.t.to_numpy()[np.clip(np.searchsorted(w.t.to_numpy(), t.to_numpy()), 0, len(w) - 1)] - t.to_numpy()) <= 2
    out = {}
    for k, name in TC_KEYS.items():
        if name in w:
            v = np.interp(t.to_numpy(), w.t.to_numpy(), w[name].to_numpy(), left=np.nan, right=np.nan)
            out[k] = series(pd.Series(np.where(near, v, np.nan)), 1)
    return out


LV_KEYS = {"lvV": ("pack_V", 2), "lvCmin": ("cell_min_V", 3), "lvCmax": ("cell_max_V", 3),
           "lvI": ("current_A", 2), "lvT": ("temp_max_C", 1), "lvSoc": ("soc_pct", 1)}


def lv_summary(lv: pd.DataFrame | None, t0: float, t1: float) -> dict | None:
    """Per-run LV battery figures for the summary tiles and the run table."""
    if lv is None or lv.empty:
        return None
    w = lv[(lv.t >= t0) & (lv.t <= t1)].sort_values("t")
    if len(w) < 5:
        return None
    ah = float(w.ah_used.iloc[-1] - w.ah_used.iloc[0]) if "ah_used" in w else float("nan")
    return {
        "v0": round(float(w.pack_V.iloc[:20].median()), 2), "v1": round(float(w.pack_V.iloc[-20:].median()), 2),
        "cmin": round(float(w.cell_min_V.min()), 3), "spread": round(float(w.cell_spread_mV.max()), 0),
        "imax": round(float(w.current_A.max()), 1), "imean": round(float(w.current_A.mean()), 1),
        "tmax": round(float(w.temp_max_C.max()), 1) if w.temp_max_C.notna().any() else None,
        "ah": round(ah, 2), "pct": round(100 * ah / LV_CAPACITY_AH, 1),
        "soc0": round(float(w.soc_pct.dropna().iloc[0]), 1) if w.soc_pct.notna().any() else None,
        "soc1": round(float(w.soc_pct.dropna().iloc[-1]), 1) if w.soc_pct.notna().any() else None,
    }


def lv_on_grid(lv: pd.DataFrame | None, t: pd.Series) -> dict:
    """LV BMS readings (~0.1-1.5 s apart) held onto the run's 10 Hz grid (max 3 s)."""
    if lv is None or lv.empty:
        return {}
    w = lv[(lv.t >= t.iloc[0] - 3) & (lv.t <= t.iloc[-1] + 3)].sort_values("t")
    if len(w) < 5:
        return {}
    m = pd.merge_asof(pd.DataFrame({"t": t.to_numpy()}), w, on="t", direction="backward", tolerance=3.0)
    out = {k: series(m[c], dec) for k, (c, dec) in LV_KEYS.items() if c in m}
    if "ah_used" in m and m.ah_used.notna().any():                 # Ah drawn since the run started
        out["lvAh"] = series(m.ah_used - m.ah_used.dropna().iloc[0], 3)
    return out


def gopro_on_grid(clips: list[dict], g: pd.DataFrame) -> dict:
    """GoPro GPS (18 Hz) onto the run's 10 Hz grid: speed (km/h) and track (lat/lon), with the
    clock offset fitted per clip against the front wheel speed (fe02can.gopro.align)."""
    if not clips or "veh_speed_kmh" not in g:
        return {}
    t = g.t.to_numpy()
    v = np.full(len(t), np.nan); lat = v.copy(); lon = v.copy()
    used = []
    for c in clips:
        gp = c["gps"]
        if gp.empty or gp.t.iloc[-1] < t[0] - 60 or gp.t.iloc[0] > t[-1] + 60:
            continue
        fit = gopro.align(gp, t, g.veh_speed_kmh.to_numpy() / 3.6)
        if fit is None:
            continue
        off, rms = fit
        tg = gp.t.to_numpy() + off
        inside = (t >= tg[0]) & (t <= tg[-1])
        # no interpolation across GPS gaps > 1 s
        j = np.clip(np.searchsorted(tg, t), 1, len(tg) - 1)
        inside &= (tg[j] - tg[j - 1]) < 1.0
        v[inside] = np.interp(t[inside], tg, gp.v_ms.to_numpy() * 3.6)
        lat[inside] = np.interp(t[inside], tg, gp.lat.to_numpy())
        lon[inside] = np.interp(t[inside], tg, gp.lon.to_numpy())
        used.append({"clip": c["clip"], "offset_s": off, "rms_ms": rms})
    if not used:
        return {}
    out = {"gps": series(pd.Series(v), 1), "lat": series(pd.Series(lat), 6), "lon": series(pd.Series(lon), 6),
           "_gopro": used}
    # laps (start/finish line on the main straight) + GPS distance along the run for lap overlays
    laps = gopro.find_laps(t, lat, lon, v)
    if laps:
        dist = np.nancumsum(np.nan_to_num(v) / 3.6 * np.r_[0, np.diff(t)])
        out["gd"] = series(pd.Series(np.where(np.isfinite(v), dist, np.nan)), 1)
        out["_laps"] = laps
    return out


def lap_rows(laps: list[dict], t0: float, lock: list, spin: list) -> list:
    """Laps relative to the run start, with the rear lock-ups / spins that fall in each."""
    rows = []
    for L in laps:
        a, b = L["t0"] - t0, L["t1"] - t0
        rows.append({"n": L["n"], "a": round(a, 2), "b": round(b, 2), "time": L["time_s"], "dist": L["dist_m"],
                     "vmax": L["vmax"],
                     "lockSX": sum(1 for e in lock if a <= e[0] < b and e[2] == 3),
                     "lockDX": sum(1 for e in lock if a <= e[0] < b and e[2] == 4),
                     "spin": sum(1 for e in spin if a <= e[0] < b)})
    return rows


def run_payload(r, temps: pd.DataFrame | None = None, lv: pd.DataFrame | None = None,
                wt_summary: dict | None = None, clips: list | None = None) -> dict:
    g = r.ts
    t0 = r.t0
    P = col(g, "bms_V_pack") * col(g, "bms_I_A") / 1000
    front = g[[c for c in ("inv1_T_motor_C", "inv2_T_motor_C") if c in g]]
    d = {
        "t": [round(float(v), 1) for v in g.t - t0],
        "v": series(col(g, "veh_speed_kmh"), 1),
        "w3": series(col(g, "wheel3_speed_kmh"), 1), "w4": series(col(g, "wheel4_speed_kmh"), 1),
        "apps": series(col(g, "vcu_apps_pct"), 0),
        # brake byte only once the firmware sends a real value (stuck at 99 % until Nov 2026)
        **({"brk": series(col(g, "vcu_brake_pct"), 0)} if col(g, "vcu_brake_pct").nunique() > 2 else {}),
        "tq": series(col(g, "inv3_sp_torque_pos_raw") / 10, 1),
        # wheel torque (motor torque from Iq x gear ratio; commanded = limit x Mn x gear ratio)
        "wt3": series(col(g, "inv3_iq_raw") * NM_PER_IQ_RAW * GEAR_RATIO, 1),
        "wt4": series(col(g, "inv4_iq_raw") * NM_PER_IQ_RAW * GEAR_RATIO, 1),
        "wtCmd": series(col(g, "inv3_sp_torque_pos_raw") / 1000 * NM_AT_FULL_LIMIT * GEAR_RATIO, 1),
        "iq3": series(col(g, "inv3_iq_A"), 1), "iq4": series(col(g, "inv4_iq_A"), 1),
        "p": series(P, 2), "i": series(col(g, "bms_I_A"), 2), "u": series(col(g, "bms_V_pack"), 0),
        "cmin": series(col(g, "bms_V_cell_min"), 3), "cmax": series(col(g, "bms_V_cell_max"), 3),
        "tm3": series(col(g, "inv3_T_motor_C"), 1, 0), "tm4": series(col(g, "inv4_T_motor_C"), 1, 0),
        "tmf": series(front.where(front > 0).max(axis=1) if len(front.columns) else col(g, "x"), 1),
        "ti3": series(col(g, "inv3_T_igbt_C"), 1, 0), "ti4": series(col(g, "inv4_T_igbt_C"), 1, 0),
        "tv3": series(col(g, "inv3_T_inverter_C"), 1, 0), "tv4": series(col(g, "inv4_T_inverter_C"), 1, 0),
        "tc": series(col(g, "bms_T_max_C"), 2),
        "ax": series(col(g, "veh_ax_g"), 3),
    }
    # IMU, steering, GPS speed (0x670/0x674/0x678), only once the VCU sends them
    if "gps_speed_ms" in g:
        g = g.assign(gps_speed_kmh=g.gps_speed_ms * 3.6)
    for k, c, dec in (("iax", "imu_ax_g", 3), ("iay", "imu_ay_g", 3), ("iaz", "imu_az_g", 3),
                      ("igx", "imu_gx_dps", 1), ("igy", "imu_gy_dps", 1), ("igz", "imu_gz_dps", 1),
                      ("iroll", "imu_roll_deg", 2), ("ipitch", "imu_pitch_deg", 2), ("iyaw", "imu_yaw_deg", 2),
                      ("steer", "steering_pct", 0), ("gps", "gps_speed_kmh", 1)):
        if c in g and g[c].notna().any():
            d[k] = series(g[c], dec)
    d.update(picolog_on_grid(temps, g.t))
    d.update(lv_on_grid(lv, g.t))
    gpd = gopro_on_grid(clips or [], g)
    gopro_info = gpd.pop("_gopro", None)
    laps = gpd.pop("_laps", [])
    d.update(gpd)
    tc_max = {k: (max([x for x in d[k] if x is not None], default=None)) for k in TC_KEYS if k in d}
    ev = r.wheel_events()
    lock = spin = []
    if len(ev):
        lock = [[round(e.t - t0, 2), round(e.duration_s, 2), int(e.wheel)]
                for e in ev[(ev.event == "lock") & (ev.wheel > 2)].itertuples()]
        spin = [[round(e.t - t0, 2), round(e.duration_s, 2), int(e.wheel)] for e in ev[ev.event == "spin"].itertuples()]
    codes = r.fault_codes()
    def frame_max(kind: str, cols=("inv3", "inv4"), lo=0.0) -> float:
        """Max over every decoded frame (not the 10 Hz grid, which can miss short peaks)."""
        vals = []
        for i, inv in enumerate(cols, 3):
            a = r.decoded().get(f"AMK{i}_ActualValues2")
            if a is not None and f"{inv}_{kind}" in a:
                v = a[f"{inv}_{kind}"]
                vals.append(v[v > lo].max())
        vals = [v for v in vals if np.isfinite(v)]
        return round(float(max(vals)), 1) if vals else float("nan")
    dist = float((col(g, "veh_speed_kmh").fillna(0) / 3.6 * 0.1).sum())
    return {
        "run": r.number, "side": r.side, "log": r.session,
        "start": hms(r.t0), "end": hms(r.t1), "t0": r.t0, "dur": r.duration_s,
        "dist": int(round(dist)), "vmax": round(float(col(g, "veh_speed_kmh").max()), 1),
        "ipk": round(float(col(g, "bms_I_A").max()), 1), "ppk": round(float(P.max()), 1),
        "soc0": float(col(g, "bms_SOC_pct").iloc[:30].median()), "soc1": float(col(g, "bms_SOC_pct").iloc[-30:].median()),
        "cmin": round(float(col(g, "bms_V_cell_min").min()), 2),
        "tmot": frame_max("T_motor_C"),
        "tigbt": frame_max("T_igbt_C"),
        "tcell": round(float(col(g, "bms_T_max_C").max()), 2),
        "nlock": len(lock), "nspin": len(spin),
        "faults": [round(t - t0, 2) for t in codes], "fault_codes": [c for c in codes.values()],
        "tc_max": tc_max,
        "lv": lv_summary(lv, r.t0, r.t1),
        "gopro": gopro_info,
        "laps": lap_rows(laps, t0, lock, spin),
        "wt": wt_summary.get(r.number) if wt_summary else None,
        "lock": lock, "spin": spin, "d": d,
    }


def clean_json(obj) -> str:
    return json.dumps(obj, separators=(",", ":"), allow_nan=False, default=float)


def nan_to_none(o):
    if isinstance(o, float) and not np.isfinite(o):
        return None
    if isinstance(o, dict):
        return {k: nan_to_none(v) for k, v in o.items()}
    if isinstance(o, list):
        return [nan_to_none(v) for v in o]
    return o


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=ROOT / "out", type=Path, help="decoded data from analyze.py")
    ap.add_argument("--site", default=ROOT / "site", type=Path)
    ap.add_argument("--template", default=ROOT / "web" / "telemetry" / "index.html", type=Path)
    a = ap.parse_args()

    (a.site / "data").mkdir(parents=True, exist_ok=True)
    days = []
    for date in test_days(a.out):
        runs = [r for r in day_runs(a.out, date) if r.dynamic]
        if not runs:
            print(f"{date}: no driving runs, skipped")
            continue
        tf = a.out / "temps" / f"{date}.csv"
        temps = pd.read_csv(tf) if tf.exists() else None
        lf = a.out / "lvbms" / f"{date}.csv"
        lv = pd.read_csv(lf) if lf.exists() else None
        wf = ROOT / "reports" / f"wheel_torque_{date}.csv"     # scripts/wheel_torque.py (100 Hz peaks)
        wt_summary = None
        if wf.exists():
            w = pd.read_csv(wf)
            wt_summary = {}
            for run, g in w.groupby("run"):
                rear = g[g.wheel.str.contains("rear")]
                wt_summary[int(run)] = {
                    "peak3": float(rear[rear.wheel.str.startswith("INV3")].peak_Nm.iloc[0]),
                    "peak4": float(rear[rear.wheel.str.startswith("INV4")].peak_Nm.iloc[0]),
                    "axle": float(rear.rear_axle_peak_Nm.iloc[0]),
                    "mean": float(rear.mean_driving_Nm.mean()), "cmd": float(rear.commanded_peak_Nm.max()),
                }
        clips = gopro.load_clips(ROOT / "data" / "gopro", ROOT / "gopro")
        payload = [nan_to_none(run_payload(r, temps, lv, wt_summary, clips)) for r in runs]
        txt = clean_json({"date": date, "gear_ratio": GEAR_RATIO, "r_roll_m": R_ROLL_M,
                          "lv_capacity_ah": LV_CAPACITY_AH, "runs": payload})
        (a.site / "data" / f"{date}.json").write_text(txt)
        days.append({
            "date": date, "file": f"data/{date}.json",
            "runs": [{k: p[k] for k in ("run", "start", "end", "dist", "vmax", "nlock")}
                     | {"faults": len(p["faults"])} for p in payload],
        })
        print(f"{date}: {len(runs)} driving runs, {len(txt) / 1e6:.2f} MB")
    (a.site / "data" / "index.json").write_text(clean_json({"days": days}))
    shutil.copy(a.template, a.site / "index.html")
    print("wrote", a.site)


if __name__ == "__main__":
    main()
