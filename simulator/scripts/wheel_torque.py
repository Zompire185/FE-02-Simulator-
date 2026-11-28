#!/usr/bin/env python3
"""Torque delivered to each wheel, per run, from the AMK torque current (100 Hz).

    python3 scripts/wheel_torque.py               # all test days found in out/
    python3 scripts/wheel_torque.py --calibrate   # re-check the torque scale (coast-down + pulls)

wheel torque = motor torque x gear ratio (14.5); motor torque = Iq_raw x 10.9 Nm / 6260
(Iq-to-limit calibration x vehicle-dynamics scale 1.11, fe02can/vehicle.py; REPORT 4.8).
Gearbox losses are not applied (the scale fit already absorbs them, since it compares with the
car's acceleration).
INV1/INV2 = front (not driven), INV3/INV4 = rear (driven); left/right is not known.

Output: reports/wheel_torque_<date>.csv - per run and wheel: peak, p95 and mean torque while
driving (> 5 Nm), commanded peak, time at >= 95 % of the limit, and rear-axle peak.
"""
from __future__ import annotations

import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from fe02can.runs import day_runs, test_days  # noqa: E402
from fe02can.vehicle import GEAR_RATIO, NM_PER_IQ_RAW, NM_AT_FULL_LIMIT  # noqa: E402

CET = timezone(timedelta(hours=1))


def hm(t):
    return datetime.fromtimestamp(t, CET).strftime("%H:%M:%S")


def calibrate(out: Path):
    """Re-check the torque scale: drag from coast-downs, then k from the pulls (REPORT 4.8)."""
    from fe02can.analysis import coast_drag, torque_scale_fit
    from fe02can.vehicle import (add_vehicle_signals, VEHICLE_MASS_KG, ROTATING_MASS_FACTOR,
                                 TORQUE_SCALE)
    m_eff = VEHICLE_MASS_KG * ROTATING_MASS_FACTOR
    series = []
    for f in sorted(out.glob("*/*/timeseries_10Hz.csv")):
        ts = pd.read_csv(f)
        ts = add_vehicle_signals(ts[ts.run >= 0].reset_index(drop=True)) if "run" in ts else ts
        series.append((f.parent.name, ts))
    drag = pd.concat([coast_drag(ts, m_eff) for _, ts in series], ignore_index=True).astype(float)
    if len(drag) < 50:
        sys.exit("not enough coast-down samples (needs a day with the real brake signal)")
    v = drag.v_kmh / 3.6
    c0, c2 = np.linalg.lstsq(np.c_[np.ones(len(v)), v ** 2], drag.drag_N, rcond=None)[0]
    print(f"coast-down: {len(drag)} samples, drag = {c0:.0f} N + {c2:.3f} v^2 (v m/s); "
          f"{c0 + c2 * (30 / 3.6) ** 2:.0f} N at 30 km/h")
    drag.groupby(pd.cut(drag.v_kmh, [10, 20, 30, 40, 50, 65]), observed=True).drag_N.agg(["size", "median"]).round(0) \
        .to_csv(ROOT / "reports" / "coast_drag.csv")
    k = torque_scale_fit([ts for _, ts in series], c0, c2, m_eff)
    print(f"pulls: {len(k)} samples, k = {k.median():.3f} (IQR {k.quantile(.25):.3f}-{k.quantile(.75):.3f}) "
          f"relative to the current calibration (TORQUE_SCALE = {TORQUE_SCALE}) -> suggested TORQUE_SCALE "
          f"{TORQUE_SCALE * k.median():.3f}")


def main():
    out = ROOT / "out"
    if "--calibrate" in sys.argv:
        calibrate(out)
        return
    for date in test_days(out):
        rows = []
        for r in day_runs(out, date):
            if not r.dynamic:
                continue
            dec = r.decoded()
            axle = None
            for i in (1, 2, 3, 4):
                a = dec.get(f"AMK{i}_ActualValues1")
                if a is None:
                    continue
                T = a[f"inv{i}_iq_raw"].to_numpy() * NM_PER_IQ_RAW * GEAR_RATIO
                on = a[f"inv{i}_InverterOn"].to_numpy() == 1
                sp = dec.get(f"AMK{i}_Setpoints")
                cmd = (sp[f"inv{i}_sp_torque_pos_raw"].max() / 1000 * NM_AT_FULL_LIMIT * GEAR_RATIO) if sp is not None else 0.0
                drive = on & (T > 5)
                full = (sp is not None) and cmd > 0
                t_full = 0.0
                if full:
                    lim = pd.merge_asof(a[["t"]], sp[["t", f"inv{i}_sp_torque_pos_raw"]].sort_values("t"), on="t",
                                        direction="backward", tolerance=0.05)[f"inv{i}_sp_torque_pos_raw"].to_numpy()
                    lim_nm = lim / 1000 * NM_AT_FULL_LIMIT * GEAR_RATIO
                    at = drive & (lim_nm > 5) & (T >= 0.95 * lim_nm)
                    t_full = float(at.sum()) / 100
                rows.append({
                    "run": r.number, "start": hm(r.t0), "wheel": f"INV{i} ({'rear' if i > 2 else 'front'})",
                    "driven": bool(on.any()),
                    "peak_Nm": round(float(T.max()), 1) if on.any() else 0.0,
                    "p95_Nm": round(float(np.percentile(T[drive], 95)), 1) if drive.any() else 0.0,
                    "mean_driving_Nm": round(float(T[drive].mean()), 1) if drive.any() else 0.0,
                    "driving_s": round(float(drive.sum()) / 100, 1),
                    "commanded_peak_Nm": round(float(cmd), 1),
                    "at_limit_s": round(t_full, 1),
                })
                if i > 2:
                    s = pd.Series(T, index=np.round(a.t.to_numpy(), 2))
                    s = s[~s.index.duplicated()]
                    axle = s if axle is None else axle.add(s, fill_value=np.nan)
            if axle is not None:
                for row in rows:
                    if row["run"] == r.number:
                        row["rear_axle_peak_Nm"] = round(float(axle.max()), 1)
        if rows:
            df = pd.DataFrame(rows)
            df.to_csv(ROOT / "reports" / f"wheel_torque_{date}.csv", index=False)
            print(f"{date}:")
            print(df[df.driven | df.wheel.str.contains("rear")].to_string(index=False))


if __name__ == "__main__":
    main()
