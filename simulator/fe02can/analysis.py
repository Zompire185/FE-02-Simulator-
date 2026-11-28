"""Higher-level analyses on decoded, cleaned FE-02 data (dynamic runs)."""
from __future__ import annotations

import numpy as np
import pandas as pd


def detect_pulls(ts: pd.DataFrame, i_on: float = 10.0, min_s: float = 1.0) -> pd.DataFrame:
    """Find traction events: continuous stretches with pack current > ``i_on`` A.

    ``ts`` is the 10 Hz grid from ``to_timeseries`` (+ ``run`` column from analyze.drop_gaps).
    Returns one row per pull with peak / energy figures.
    """
    I = ts.bms_I_A.to_numpy(dtype=float)
    on = np.nan_to_num(I, nan=0) > i_on
    # do not merge across runs / gaps
    edges = np.flatnonzero(np.diff(np.r_[0, on.astype(int), 0]))
    rows = []
    for a, b in zip(edges[::2], edges[1::2]):
        seg = ts.iloc[a:b]
        dur = len(seg) / 10
        if dur < min_s or seg.run.nunique() > 1:
            continue
        pre = ts.iloc[max(0, a - 10):a]  # 1 s before the pull = (almost) rest voltage
        V, Ic = seg.bms_V_pack.to_numpy(float), seg.bms_I_A.to_numpy(float)
        P = V * Ic
        rear = np.nanmax(np.c_[seg.get("inv3_speed_rpm", np.nan), seg.get("inv4_speed_rpm", np.nan)], axis=1)
        rows.append({
            "t_start": seg.t.iloc[0], "duration_s": dur,
            "I_peak_A": np.nanmax(Ic), "P_peak_kW": np.nanmax(P) / 1e3,
            "E_Wh": np.nansum(P) * 0.1 / 3600,
            "V_rest": np.nanmedian(pre.bms_V_pack) if len(pre) else np.nan,
            "V_min": np.nanmin(V),
            "Vcell_min": np.nanmin(seg.bms_V_cell_min),
            "rear_rpm_max": np.nanmax(rear) if np.isfinite(rear).any() else np.nan,
            "iq_rear_max_A": np.nanmax(np.c_[seg.get("inv3_iq_A", np.nan), seg.get("inv4_iq_A", np.nan)]),
            "torque_limit_max_pctMn": np.nanmax(seg.get("inv3_sp_torque_pos_raw", pd.Series(np.nan))) / 10,
            "apps_max": np.nanmax(seg.get("vcu_apps_pct", pd.Series(np.nan))),
            "v_start_kmh": seg.get("veh_speed_kmh", pd.Series(np.nan)).iloc[0],
            "v_max_kmh": np.nanmax(seg.get("veh_speed_kmh", pd.Series(np.nan))),
            "ax_max_g": np.nanmax(seg.get("veh_ax_g", pd.Series(np.nan))),
            "rear_slip_max": np.nanmax(seg.get("rear_slip", pd.Series(np.nan))),
            "rear_slip_gt10pct_s": float((seg.get("rear_slip", pd.Series(np.nan)) > 0.10).sum()) / 10,
        })
    return pd.DataFrame(rows)


def pack_resistance(ts: pd.DataFrame) -> dict:
    """Fit V = OCV0 + k*t - R*I per run (OCV drifts slowly with SOC).

    Uses only 0x666 rows (V and I come from the same frame, so they are synchronous).
    Returns R in mOhm for the pack and the min-cell, plus the fit quality.
    """
    d = ts[["t", "run", "bms_V_pack", "bms_I_A", "bms_V_cell_min"]].dropna()
    d = d[d.run >= 0]
    if d.bms_I_A.max() < 20:
        return {}
    cols, Vp, Vc = [], [], []
    X = []
    runs = sorted(d.run.unique())
    for k, r in enumerate(runs):
        m = (d.run == r).to_numpy()
        tt = d.t.to_numpy() - d.t.to_numpy()[m][0]
        X.append(np.c_[np.where(m, 1.0, 0.0), np.where(m, tt, 0.0)])
    X = np.hstack(X + [-d.bms_I_A.to_numpy()[:, None]])
    out = {}
    for name, y in (("pack", d.bms_V_pack.to_numpy()), ("cell_min", d.bms_V_cell_min.to_numpy())):
        coef, *_ = np.linalg.lstsq(X, y, rcond=None)
        resid = y - X @ coef
        out[f"R_{name}_mOhm"] = coef[-1] * 1e3
        out[f"rmse_{name}_V"] = float(np.sqrt(np.mean(resid ** 2)))
    out["samples"] = len(d)
    return out


def speed_calibration(ts: pd.DataFrame, gear_ratio: float = 14.5) -> dict:
    """Fit the effective rolling radius from the *undriven* front motors vs GPS speed.

    0x2FE carries (uint8)GPS m/s, i.e. floor(v): +0.5 m/s is added to remove the truncation
    bias, the GPS lag is chosen by maximum correlation, and only v >= 7 m/s is used (at low
    speed the 1 m/s quantisation and the lag dominate)."""
    d = ts[(ts.run >= 0)].copy()
    front = (d.inv1_speed_rpm.abs() + d.inv2_speed_rpm.abs()) / 2
    gps = d.vcu_gps_speed_ms + 0.5
    best = (0, -1.0)
    for lag in range(0, 41):  # GPS lags behind the wheels; shift wheels forward by lag*0.1 s
        f = front.shift(lag)
        m = (d.vcu_gps_speed_ms >= 2) & f.notna()
        if m.sum() < 100:
            continue
        c = np.corrcoef(f[m], gps[m])[0, 1]
        if c > best[1]:
            best = (lag, c)
    lag = best[0]
    f = front.shift(lag)
    m = (d.vcu_gps_speed_ms >= 7) & f.notna()
    rpm_per_ms = float(np.sum(f[m] * gps[m]) / np.sum(gps[m] ** 2))
    rear = (d.inv3_speed_rpm + d.inv4_speed_rpm) / 2
    mm = front > 2000
    return {"gps_lag_s": lag / 10, "corr": best[1], "rpm_per_m_s": rpm_per_ms,
            "r_roll_fit_m": 60 * gear_ratio / (2 * np.pi * rpm_per_ms),
            "rear_over_front_median": float((rear[mm] / front[mm]).median()),
            "rear_over_front_p95": float((rear[mm] / front[mm]).quantile(0.95))}


def node_dropouts(frames: pd.DataFrame, node_id: int = 0x2FE, ref_id: int = 0x283,
                  min_gap_s: float = 0.5) -> pd.DataFrame:
    """Gaps in ``node_id`` while ``ref_id`` keeps arriving (so it is not a logger/telemetry
    outage): the node really went silent - reset, bus-off or lost power."""
    t = frames.loc[frames.id == node_id, "t"].to_numpy()
    r = frames.loc[frames.id == ref_id, "t"].to_numpy()
    if len(t) < 2 or len(r) < 2:
        return pd.DataFrame(columns=["t_start", "gap_s", "ref_frames_in_gap"])
    dt = np.diff(t)
    rows = []
    for k in np.flatnonzero(dt > min_gap_s):
        n_ref = int(np.searchsorted(r, t[k + 1]) - np.searchsorted(r, t[k]))
        expected = dt[k] * 100  # ref is a 100 Hz AMK message
        if n_ref > 0.8 * expected:
            rows.append({"t_start": t[k], "gap_s": dt[k], "ref_frames_in_gap": n_ref})
    return pd.DataFrame(rows)


def wheel_speeds_100hz(decoded: dict) -> pd.DataFrame:
    """All four wheel speeds [km/h] on the INV3 Actual Values 1 timeline (100 Hz)."""
    from .vehicle import RPM_TO_MS
    base = decoded["AMK3_ActualValues1"][["t"]].sort_values("t")
    for i in (1, 2, 3, 4):
        d = decoded[f"AMK{i}_ActualValues1"][["t", f"inv{i}_speed_rpm"]].sort_values("t")
        base = pd.merge_asof(base, d, on="t", direction="nearest", tolerance=0.02)
        base[f"w{i}"] = base.pop(f"inv{i}_speed_rpm").abs() * RPM_TO_MS * 3.6
    return base


def wheel_events(decoded: dict, lock_frac: float = 0.15, spin_frac: float = 0.30,
                 v_min_kmh: float = 20.0, min_s: float = 0.05) -> pd.DataFrame:
    """Wheel lock-ups (a wheel < ``lock_frac`` x the fastest wheel) and wheelspin of the
    driven rears (> (1+``spin_frac``) x the faster front wheel), for >= ``min_s``."""
    if not all(f"AMK{i}_ActualValues1" in decoded for i in (1, 2, 3, 4)):
        return pd.DataFrame()
    w = wheel_speeds_100hz(decoded)
    W = w[["w1", "w2", "w3", "w4"]]
    vmax = W.max(axis=1)
    vfront = w[["w1", "w2"]].max(axis=1)
    rows = []
    for i in (1, 2, 3, 4):
        conds = [("lock", (w[f"w{i}"] < lock_frac * vmax) & (vmax > v_min_kmh), vmax)]
        if i in (3, 4):
            conds.append(("spin", (w[f"w{i}"] > (1 + spin_frac) * vfront) & (vfront > 5), vfront))
        for kind, mask, ref in conds:
            m = mask.fillna(False).to_numpy().astype(int)
            e = np.flatnonzero(np.diff(np.r_[0, m, 0]))
            for a, b in zip(e[::2], e[1::2]):
                dur = w.t.iloc[b - 1] - w.t.iloc[a]
                if dur >= min_s:
                    rows.append({"t": w.t.iloc[a], "wheel": i, "event": kind, "duration_s": dur,
                                 "ref_speed_kmh": float(ref.iloc[a]),
                                 "peak_wheel_kmh": float(w[f"w{i}"].iloc[a:b].max())})
    return pd.DataFrame(rows).sort_values("t").reset_index(drop=True) if rows else pd.DataFrame()


def telemetry_coverage(vehicle: pd.DataFrame, pit: pd.DataFrame, tol_s: float = 1e-4) -> tuple[pd.DataFrame, np.ndarray]:
    """Compare a pit-side telemetry log with the on-car log of the same period.

    The telemetry sender forwards the car logger's own timestamps (rounded to ~1 us), so each
    car frame is matched to the pit frame with the same CAN ID within ``tol_s`` and the same
    payload. Returns (per-ID table, boolean array 'received' aligned with ``vehicle`` rows).
    """
    B = [f"b{i}" for i in range(8)]
    w = (256 ** np.arange(8, dtype=np.uint64))
    vpl = (vehicle[B].to_numpy().astype(np.uint64) * w).sum(axis=1)
    ppl = (pit[B].to_numpy().astype(np.uint64) * w).sum(axis=1)
    v = vehicle[["t", "id"]].assign(pl=vpl, row=np.arange(len(vehicle)))
    p = pit[["t", "id"]].assign(pl=ppl)
    received = np.zeros(len(vehicle), dtype=bool)
    rows = []
    for cid, gv in v.groupby("id"):
        gp = p[p.id == cid].sort_values("t").rename(columns={"t": "tp", "pl": "plp"})[["tp", "plp"]]
        m = pd.merge_asof(gv.sort_values("t"), gp, left_on="t", right_on="tp", direction="nearest", tolerance=tol_s)
        ok = (m.plp == m.pl).to_numpy()
        received[m.row.to_numpy()[ok]] = True
        rows.append({"id": f"0x{cid:X}", "vehicle_frames": len(gv), "pit_frames": len(gp),
                     "received_pct": round(100 * ok.mean(), 2),
                     "payload_mismatch": int((m.tp.notna() & ~ok).sum())})
    return pd.DataFrame(rows), received


def coast_drag(ts: pd.DataFrame, m_eff: float, min_s: float = 1.0) -> pd.DataFrame:
    """Drag force from natural coast-downs: no motor torque, brake released (needs the real
    0x2FE brake byte, i.e. 14/11/2026 on), APPS 0, no wheel slip/lock, 10-65 km/h, stretches of
    >= ``min_s``. Returns samples with v [km/h] and drag D = -m_eff * a [N]."""
    if "vcu_brake_pct" not in ts or ts.vcu_brake_pct.nunique() <= 2 or "rear_axle_torque_Nm" not in ts:
        return pd.DataFrame(columns=["v_kmh", "drag_N"])
    v = ts.veh_speed_kmh
    a = ts.veh_ax_g * 9.81
    brake_rest = ts.vcu_brake_pct.quantile(0.5)                  # ~9 % offset at rest
    c = ((v > 10) & (v < 65) & (ts.rear_slip.abs() < 0.05) & (ts.rear_axle_torque_Nm.abs() < 10)
         & (ts.vcu_brake_pct <= brake_rest + 3) & (ts.vcu_apps_pct == 0) & (a < 0.3))
    grp = (c.astype(int).diff() != 0).cumsum()
    c &= c.astype(int).groupby(grp).transform("sum") >= min_s * 10
    return pd.DataFrame({"v_kmh": v[c].to_numpy(), "drag_N": (-m_eff * a[c]).to_numpy()})


def torque_scale_fit(pull_ts: list[pd.DataFrame], drag_c0: float, drag_c2: float, m_eff: float) -> pd.Series:
    """k = (m_eff * a + drag(v)) / F_model during clean pulls, where F_model is the tractive force
    from the current torque calibration (``tractive_force_N``). k = 1 means the calibration
    matches the car's measured acceleration; drag(v) = c0 + c2 * v^2 (v in m/s)."""
    out = []
    for ts in pull_ts:
        v = ts.veh_speed_kmh
        a = ts.veh_ax_g * 9.81
        p = (v > 10) & (v < 60) & (ts.rear_slip.abs() < 0.05) & (ts.tractive_force_N > 600) & (a > 0.5)
        drag = drag_c0 + drag_c2 * (v[p] / 3.6) ** 2
        out.append((m_eff * a[p] + drag) / ts.tractive_force_N[p])
    return pd.concat(out) if out else pd.Series(dtype=float)
