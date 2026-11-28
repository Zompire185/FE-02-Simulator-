#!/usr/bin/env python3
"""Decode and analyse every FE-02 CAN log session.

Usage:
    ./scripts/fetch_data.sh          # once: unpack logs from the can-logs-vehicle / main branches into data/
    python3 scripts/analyze.py       # decode everything, write reports/ and out/

Outputs
    out/<side>/<session>/timeseries_10Hz.csv   all decoded signals on a 10 Hz grid (not committed)
    out/<side>/<session>/<Message>.csv         every decoded frame, per message      (not committed)
    reports/sessions.csv                       one row per session (duration, frames, loss, key stats)
    reports/message_rates.csv                  per session / CAN ID rate, jitter, worst gap
    reports/figures/<side>_<session>_*.png     plots
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from fe02can.logs import discover_sessions, clean, mark_retransmissions, Session  # noqa: E402
from fe02can.signals import MESSAGES, decode_frames, to_timeseries  # noqa: E402
from fe02can.vehicle import add_vehicle_signals  # noqa: E402
from fe02can.analysis import detect_pulls, pack_resistance, speed_calibration, node_dropouts, wheel_events  # noqa: E402

CET = timezone(timedelta(hours=1))
COLORS = {1: "#1f77b4", 2: "#17becf", 3: "#d62728", 4: "#ff7f0e"}


def local(t: float) -> str:
    return datetime.fromtimestamp(t, CET).strftime("%Y-%m-%d %H:%M:%S")


# ----------------------------------------------------------------------------- bus statistics
def message_rates(s: Session) -> pd.DataFrame:
    rows = []
    f = s.frames.copy()
    f["dup"] = mark_retransmissions(f)
    for (bus, cid), g in f.groupby(["bus", "id"]):
        dup_pct = 100 * g.dup.mean()
        g = g[~g.dup]
        t = g.t.to_numpy()
        dt = np.diff(t)
        m = MESSAGES.get(int(cid))
        rows.append({
            "side": s.side, "session": s.name, "bus": bus, "id": f"0x{cid:03X}",
            "message": m.name if m else "UNKNOWN", "frames": len(t), "retransmit_pct": dup_pct,
            "rate_hz": (len(t) - 1) / (t[-1] - t[0]) if len(t) > 1 and t[-1] > t[0] else np.nan,
            "expected_hz": m.expected_hz if m else np.nan,
            "period_median_ms": np.median(dt) * 1e3 if len(dt) else np.nan,
            "period_p99_ms": np.percentile(dt, 99) * 1e3 if len(dt) else np.nan,
            "max_gap_s": dt.max() if len(dt) else np.nan,
            "gaps_over_0.5s": int((dt > 0.5).sum()),
            "first": local(t[0]), "last": local(t[-1]),
        })
    return pd.DataFrame(rows)


# ----------------------------------------------------------------------------- per-session analysis
def integrate(t, y):
    """Rectangle integration on the regular grid; NaN samples (gaps) contribute nothing."""
    if np.isfinite(y).sum() < 2:
        return np.nan
    dt = np.median(np.diff(t))
    return float(np.nansum(y) * dt)


def session_summary(s: Session, ts: pd.DataFrame, cst: dict) -> dict:
    m = s.meta
    rx, lost = m.get("received_packets"), m.get("lost_packets")
    row = {
        "side": s.side, "session": s.name, "start": m.get("started"), "stop": m.get("stopped", "(not closed)"),
        "frames": s.n_frames, "duration_s": round(s.duration_s, 1),
        "ids": " ".join(sorted(f"{i:03X}" for i in s.frames.id.unique())) if s.n_frames else "",
        "telemetry_loss_pct": round(100 * lost / (rx + lost), 2) if rx is not None and lost is not None and (rx + lost) else np.nan,
        "error_frames": sum((m.get("error_frames") or {}).values()) if isinstance(m.get("error_frames"), dict) else 0,
        "simulated_frames": cst.get("synthetic_frames", 0), "simulated_s": round(cst.get("synthetic_s", 0), 1),
        "retransmitted_frames": cst.get("retransmitted_frames", 0),
        "real_data_s": round(int((ts.run >= 0).sum()) / 10, 1) if not ts.empty else 0,
    }
    if ts.empty:
        return row
    g = lambda c: ts[c].to_numpy(dtype=float) if c in ts else np.full(len(ts), np.nan)  # noqa: E731
    V, I = g("bms_V_pack"), g("bms_I_A")
    P = V * I
    t = ts.time_s.to_numpy()
    row.update({
        "V_pack_max": np.nanmax(V) if np.isfinite(V).any() else np.nan,
        "V_pack_min": np.nanmin(V) if np.isfinite(V).any() else np.nan,
        "I_max_A": np.nanmax(I) if np.isfinite(I).any() else np.nan,
        "I_min_A": np.nanmin(I) if np.isfinite(I).any() else np.nan,
        "P_max_kW": np.nanmax(P) / 1e3 if np.isfinite(P).any() else np.nan,
        "E_out_Wh": integrate(t, np.clip(P, 0, None)) / 3600 if np.isfinite(P).any() else np.nan,
        "E_regen_Wh": -integrate(t, np.clip(P, None, 0)) / 3600 if np.isfinite(P).any() else np.nan,
        "Ah_out": integrate(t, I) / 3600 if np.isfinite(I).any() else np.nan,
        "SOC_start": _first(g("bms_SOC_pct")), "SOC_end": _last(g("bms_SOC_pct")),
        "V_cell_min": np.nanmin(g("bms_V_cell_min")) if np.isfinite(g("bms_V_cell_min")).any() else np.nan,
        "V_cell_max": np.nanmax(g("bms_V_cell_max")) if np.isfinite(g("bms_V_cell_max")).any() else np.nan,
        "T_cell_max": np.nanmax(g("bms_T_max_C")) if np.isfinite(g("bms_T_max_C")).any() else np.nan,
    })
    for i in (1, 2, 3, 4):
        sp = g(f"inv{i}_speed_rpm")
        row[f"inv{i}_rpm_max"] = np.nanmax(np.abs(sp)) if np.isfinite(sp).any() else np.nan
        tm = g(f"inv{i}_T_motor_C")
        tm = tm[tm > -40]  # -88.x degC readings are sensor dropouts
        row[f"inv{i}_Tmotor_max"] = np.nanmax(tm) if np.isfinite(tm).any() else np.nan
        row[f"inv{i}_on_s"] = float(np.nansum(g(f"inv{i}_InverterOn"))) / 10
        row[f"inv{i}_error"] = int(np.nanmax(g(f"inv{i}_Error"))) if np.isfinite(g(f"inv{i}_Error")).any() else np.nan
    row["veh_speed_max_kmh"] = np.nanmax(g("veh_speed_kmh")) if np.isfinite(g("veh_speed_kmh")).any() else np.nan
    row["distance_km"] = float(ts["veh_distance_m"].iloc[-1]) / 1e3 if "veh_distance_m" in ts else np.nan
    row["ax_max_g"] = np.nanmax(g("veh_ax_g")) if np.isfinite(g("veh_ax_g")).any() else np.nan
    row["gps_kmh_max"] = np.nanmax(g("vcu_gps_speed_kmh")) if np.isfinite(g("vcu_gps_speed_kmh")).any() else np.nan
    row["apps_max"] = np.nanmax(g("vcu_apps_pct")) if np.isfinite(g("vcu_apps_pct")).any() else np.nan
    return row


def _first(x):
    x = x[np.isfinite(x)]
    return x[0] if len(x) else np.nan


def _last(x):
    x = x[np.isfinite(x)]
    return x[-1] if len(x) else np.nan


def drop_gaps(ts: pd.DataFrame, frames: pd.DataFrame, gap_s: float = 2.0) -> pd.DataFrame:
    """Blank grid rows that fall inside a gap of the (cleaned) log, so last-value hold never
    invents data across telemetry outages / power-off periods."""
    t = np.sort(frames.t.to_numpy())
    idx = np.searchsorted(t, ts.t.to_numpy())
    prev = t[np.clip(idx - 1, 0, len(t) - 1)]
    nxt = t[np.clip(idx, 0, len(t) - 1)]
    inside = (nxt - prev) > gap_s
    sig = [c for c in ts.columns if c not in ("t", "time_s")]
    ts.loc[inside, sig] = np.nan
    ts["run"] = np.where(inside, -1, np.cumsum(np.r_[True, np.diff(inside.astype(int)) < 0]) - 1)
    return ts


# ----------------------------------------------------------------------------- plots
def _ax_time(ax, ts):
    ax.grid(alpha=0.3)
    ax.set_xlim(ts.time_s.iloc[0], ts.time_s.iloc[-1])


def plot_overview(s: Session, ts: pd.DataFrame, out: Path, run_id: int = 0):
    has = lambda c: c in ts and ts[c].notna().any()  # noqa: E731
    panels = []
    if has("bms_V_pack"):
        panels += ["hv", "cells"]
    if any(has(f"inv{i}_speed_rpm") for i in range(1, 5)):
        panels += ["speed", "torque", "temps"]
    if has("vcu_apps_pct"):
        panels += ["driver"]
    if not panels:
        return None
    fig, axes = plt.subplots(len(panels), 1, figsize=(14, 2.6 * len(panels)), sharex=True)
    axes = np.atleast_1d(axes)
    x = ts.time_s
    for ax, p in zip(axes, panels):
        if p == "hv":
            ax.plot(x, ts.bms_V_pack, color="#1f77b4", lw=1, label="Pack voltage [V]")
            ax.set_ylabel("V")
            ax2 = ax.twinx()
            ax2.plot(x, ts.bms_I_A, color="#d62728", lw=0.8, label="Pack current [A]")
            if has("em_I_A"):
                ax2.plot(x, ts.em_I_A, color="#9467bd", lw=0.8, ls="--", label="Energy meter I [A]")
            ax2.set_ylabel("A")
            ax.set_title("HV pack (BMS 0x666/0x677)")
            h1, l1 = ax.get_legend_handles_labels()
            h2, l2 = ax2.get_legend_handles_labels()
            ax.legend(h1 + h2, l1 + l2, loc="lower left", fontsize=8)
        elif p == "cells":
            ax.plot(x, ts.bms_V_cell_max, lw=1, label="Cell V max")
            ax.plot(x, ts.bms_V_cell_min, lw=1, label="Cell V min")
            ax.set_ylabel("V")
            ax2 = ax.twinx()
            ax2.plot(x, ts.bms_SOC_pct, color="k", lw=1, label="SOC [%]")
            ax2.plot(x, ts.bms_T_max_C, color="#ff7f0e", lw=1, label="Cell T max [°C]")
            ax.set_title("Cells")
            h1, l1 = ax.get_legend_handles_labels()
            h2, l2 = ax2.get_legend_handles_labels()
            ax.legend(h1 + h2, l1 + l2, loc="lower left", fontsize=8)
        elif p == "speed":
            for i in range(1, 5):
                if has(f"wheel{i}_speed_kmh"):
                    ax.plot(x, ts[f"wheel{i}_speed_kmh"], lw=0.8, color=COLORS[i],
                            label=f"wheel {i} ({'rear, driven' if i > 2 else 'front'})")
            if has("vcu_gps_speed_kmh"):
                ax.plot(x, ts.vcu_gps_speed_kmh, color="k", lw=1, label="GPS (0x2FE, lags ~1.8 s)")
            ax.set_ylabel("km/h")
            ax.legend(loc="upper left", fontsize=8, ncol=5)
            ax.set_title("Wheel speed from motor rpm (gear 14.5, rolling radius 0.231 m)")
        elif p == "torque":
            for i in range(1, 5):
                if has(f"inv{i}_iq_A"):
                    ax.plot(x, ts[f"inv{i}_iq_A"], lw=0.8, color=COLORS[i], label=f"INV{i} Iq [A]")
            ax2 = ax.twinx()
            for i in range(1, 5):
                if has(f"inv{i}_sp_torque_pos_raw"):
                    ax2.plot(x, ts[f"inv{i}_sp_torque_pos_raw"] / 10, lw=1, ls="--", color=COLORS[i],
                             label=f"INV{i} torque limit [%Mn]")
            ax2.set_ylabel("% Mn")
            ax.set_ylabel("A")
            h1, l1 = ax.get_legend_handles_labels()
            h2, l2 = ax2.get_legend_handles_labels()
            ax.legend(h1 + h2, l1 + l2, loc="upper left", fontsize=8, ncol=3)
            ax.set_title("Torque current (actual) vs positive torque limit (setpoint)")
        elif p == "temps":
            for i in range(1, 5):
                if has(f"inv{i}_T_motor_C"):
                    tm = ts[f"inv{i}_T_motor_C"].where(ts[f"inv{i}_T_motor_C"] > -40)
                    ax.plot(x, tm, lw=1, color=COLORS[i], label=f"Motor{i}")
                    ax.plot(x, ts[f"inv{i}_T_igbt_C"], lw=0.8, ls=":", color=COLORS[i], label=f"IGBT{i}")
            ax.set_ylabel("°C")
            ax.legend(loc="upper left", fontsize=8, ncol=4)
            ax.set_title("Motor / IGBT temperature (sensor drop-outs < -40 °C removed)")
        elif p == "driver":
            ax.plot(x, ts.vcu_apps_pct, lw=1, label="APPS [%]")
            ax.plot(x, ts.vcu_brake_pct, lw=1, label="Brake [%]")
            ax.plot(x, ts.vcu_motor_map_pct, lw=1, label="Motor map [%]")
            ax.set_ylabel("%")
            ax.legend(loc="upper left", fontsize=8, ncol=3)
            ax.set_title("Driver inputs (VCU 0x2FE)")
        _ax_time(ax, ts)
    axes[-1].set_xlabel(f"time [s] from {local(ts.t.iloc[0])} (CET)")
    fig.suptitle(f"FE-02  {s.side}-side log {s.name}  -  run {run_id} "
                 f"({local(ts.t.iloc[0])[11:]} -> {local(ts.t.iloc[-1])[11:]})", fontsize=13)
    fig.tight_layout()
    p = out / f"{s.side}_{s.name}_run{run_id}.png"
    fig.savefig(p, dpi=110)
    plt.close(fig)
    return p


def plot_rates(s: Session, out: Path):
    f = s.frames
    fig, ax = plt.subplots(figsize=(14, 3.5))
    t0 = f.t.iloc[0]
    for cid, g in f.groupby("id"):
        b = np.floor(g.t - t0).astype(int)
        r = b.value_counts().sort_index()
        full = pd.Series(0, index=np.arange(0, int(f.t.iloc[-1] - t0) + 1))
        full.loc[r.index] = r.values
        m = MESSAGES.get(int(cid))
        ax.plot(full.index, full.values, lw=0.8, label=f"0x{cid:03X} {m.name if m else ''}")
    ax.set_yscale("symlog")
    ax.set_ylabel("frames / s")
    ax.set_xlabel("time [s]")
    ax.grid(alpha=0.3)
    ax.legend(fontsize=7, ncol=4, loc="lower left")
    ax.set_title(f"Message rate per CAN ID - {s.side} {s.name} (drops to 0 = gap in log / telemetry)")
    fig.tight_layout()
    p = out / f"{s.side}_{s.name}_rates.png"
    fig.savefig(p, dpi=100)
    plt.close(fig)
    return p


def plot_pack_vi(s: Session, ts: pd.DataFrame, out: Path, res: dict):
    d = ts[(ts.run >= 0)].dropna(subset=["bms_I_A", "bms_V_pack", "bms_V_cell_min"])
    fig, axes = plt.subplots(1, 2, figsize=(13, 4.5))
    for ax, col, lab, key in ((axes[0], "bms_V_pack", "Pack voltage [V]", "pack"),
                              (axes[1], "bms_V_cell_min", "Min cell voltage [V]", "cell_min")):
        sc = ax.scatter(d.bms_I_A, d[col], c=d.time_s / 60, s=3, cmap="viridis")
        ax.set_xlabel("Pack current [A] (0x666)")
        ax.set_ylabel(lab)
        ax.grid(alpha=0.3)
        ax.set_title(f"{lab.split(' [')[0]} vs current - fitted R = {res.get(f'R_{key}_mOhm', np.nan):.0f} mΩ"
                     if key == "pack" else
                     f"{lab.split(' [')[0]} vs current - fitted R = {res.get(f'R_{key}_mOhm', np.nan):.1f} mΩ")
    fig.colorbar(sc, ax=axes, label="time [min]")
    fig.suptitle(f"FE-02 pack polarisation - {s.side} {s.name}")
    p = out / f"{s.side}_{s.name}_pack_VI.png"
    fig.savefig(p, dpi=100, bbox_inches="tight")
    plt.close(fig)


def plot_pulls(s: Session, pulls: pd.DataFrame, out: Path):
    fig, axes = plt.subplots(1, 3, figsize=(14, 4))
    x = (pulls.t_start - pulls.t_start.iloc[0]) / 60
    axes[0].plot(x, pulls.P_peak_kW, "o-", ms=3)
    axes[0].set_ylabel("peak electrical power [kW]")
    axes[1].plot(x, pulls.V_rest, "o-", ms=3, label="V before pull")
    axes[1].plot(x, pulls.V_min, "o-", ms=3, label="V min in pull")
    axes[1].set_ylabel("pack voltage [V]")
    axes[1].legend(fontsize=8)
    axes[2].plot(x, pulls.Vcell_min, "o-", ms=3, color="#d62728")
    axes[2].axhline(3.0, ls="--", color="k", lw=0.8)
    axes[2].set_ylabel("min cell voltage in pull [V]")
    for ax in axes:
        ax.set_xlabel("time [min]")
        ax.grid(alpha=0.3)
    fig.suptitle(f"FE-02 traction events (|I| > 10 A for > 1 s): {len(pulls)} pulls - {s.side} {s.name}")
    fig.tight_layout()
    fig.savefig(out / f"{s.side}_{s.name}_pulls.png", dpi=100)
    plt.close(fig)


# ----------------------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=ROOT / "data", type=Path)
    ap.add_argument("--out", default=ROOT / "out", type=Path)
    ap.add_argument("--reports", default=ROOT / "reports", type=Path)
    ap.add_argument("--no-csv", action="store_true", help="skip writing decoded CSVs to out/")
    a = ap.parse_args()

    figs = a.reports / "figures"
    figs.mkdir(parents=True, exist_ok=True)
    sessions = discover_sessions(a.data)
    if not sessions:
        sys.exit("No sessions found - run ./scripts/fetch_data.sh first")

    summaries, rates, dyn = [], [], []
    for s in sessions:
        print(f"[{s.side:7s}] {s.name}: {s.n_frames} frames", flush=True)
        if not s.n_frames:
            summaries.append(session_summary(s, pd.DataFrame(), {}))
            continue
        rates.append(message_rates(s))
        plot_rates(s, figs)
        frames, cst = clean(s.frames)
        print(f"          simulated frames dropped: {cst['synthetic_frames']}, "
              f"retransmissions dropped: {cst['retransmitted_frames']}")
        if frames.empty:
            summaries.append(session_summary(s, pd.DataFrame(), cst))
            continue
        dec = decode_frames(frames)
        ts = to_timeseries(dec, rate_hz=10)
        ts = drop_gaps(ts, frames)
        ts = add_vehicle_signals(ts)
        row = session_summary(s, ts, cst)
        vd = node_dropouts(frames, 0x2FE)
        row["vcu_can2_dropouts"] = " ".join(f"{local(r.t_start)[11:]}({r.gap_s:.1f}s)" for r in vd.itertuples())
        summaries.append(row)
        pulls = detect_pulls(ts)
        if len(pulls) >= 3:
            wev = wheel_events(dec)
            if len(wev):
                wev.insert(0, "time", [local(t)[11:] for t in wev.t])
                wev.round(3).to_csv(a.reports / f"wheel_events_{s.side}_{s.name}.csv", index=False)
            res = pack_resistance(ts)
            cal = speed_calibration(ts)
            pulls.insert(0, "start", [local(t)[11:] for t in pulls.t_start])
            pulls.round(3).to_csv(a.reports / f"pulls_{s.side}_{s.name}.csv", index=False)
            dyn.append({"side": s.side, "session": s.name, "pulls": len(pulls),
                        "P_peak_kW": pulls.P_peak_kW.max(), "I_peak_A": pulls.I_peak_A.max(),
                        "Vcell_min": pulls.Vcell_min.min(), **res, **cal})
            plot_pack_vi(s, ts, figs, res)
            plot_pulls(s, pulls, figs)
        for run_id, r in ts[ts.run >= 0].groupby("run"):
            if len(r) >= 600:  # >= 60 s of data
                plot_overview(s, r.reset_index(drop=True), figs, run_id)
        if not a.no_csv:
            od = a.out / s.side / s.name
            od.mkdir(parents=True, exist_ok=True)
            ts.to_csv(od / "timeseries_10Hz.csv", index=False, float_format="%.12g")
            for name, d in dec.items():
                d.to_csv(od / f"{name}.csv", index=False, float_format="%.15g")

    pd.DataFrame(summaries).to_csv(a.reports / "sessions.csv", index=False, float_format="%.3f")
    pd.concat(rates).to_csv(a.reports / "message_rates.csv", index=False, float_format="%.2f")
    if dyn:
        pd.DataFrame(dyn).to_csv(a.reports / "dynamics.csv", index=False, float_format="%.4g")
    print("wrote", a.reports / "sessions.csv", a.reports / "message_rates.csv", figs)


if __name__ == "__main__":
    main()
