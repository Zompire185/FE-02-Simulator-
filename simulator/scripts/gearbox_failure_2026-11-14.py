#!/usr/bin/env python3
"""Figure of the rear-left gearbox seizure on 14/11/2026, 12:33:57 (REPORT 4.9).

    python3 scripts/gearbox_failure_2026-11-14.py   -> reports/figures/gearbox_failure_2026-11-14.png
"""
from __future__ import annotations

import sys
from pathlib import Path

import matplotlib
import numpy as np
import pandas as pd

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from fe02can.vehicle import RPM_TO_MS, NM_PER_IQ_RAW, GEAR_RATIO  # noqa: E402

S = ROOT / "out" / "vehicle" / "2026-11-14_09-14-19"
T0 = pd.Timestamp("2026-11-14 12:33:45", tz="Europe/Rome").timestamp()
T1 = T0 + 25
EVENT = pd.Timestamp("2026-11-14 12:33:57.6", tz="Europe/Rome").timestamp()
NAMES = {1: "ant. (INV1)", 2: "ant. (INV2)", 3: "post. SX (INV3)", 4: "post. DX (INV4)"}
COL = {1: "#9aa0a6", 2: "#5f6368", 3: "#d62728", 4: "#1f77b4"}


def main():
    A = {i: pd.read_csv(S / f"AMK{i}_ActualValues1.csv") for i in (1, 2, 3, 4)}
    sp = pd.read_csv(S / "AMK3_Setpoints.csv")
    v = pd.read_csv(S / "VCU_Display.csv")
    w = lambda d: d[(d.t >= T0) & (d.t <= T1)]  # noqa: E731
    fig, ax = plt.subplots(3, 1, figsize=(13, 9), sharex=True)
    for i in (1, 2, 3, 4):
        a = w(A[i])
        ax[0].plot(a.t - EVENT, a[f"inv{i}_speed_rpm"].abs() * RPM_TO_MS * 3.6, lw=1.6 if i > 2 else 1,
                   color=COL[i], label=f"ruota {NAMES[i]}")
    ax[0].set_ylabel("km/h"); ax[0].set_title("Velocità ruote (da giri motore)", loc="left")
    for i in (3, 4):
        a = w(A[i])
        ax[1].plot(a.t - EVENT, a[f"inv{i}_iq_raw"] * NM_PER_IQ_RAW * GEAR_RATIO, lw=1.4, color=COL[i],
                   label=f"coppia ruota {NAMES[i]}")
    s = w(sp)
    ax[1].step(s.t - EVENT, s.inv3_sp_torque_pos_raw / 1000 * NM_PER_IQ_RAW * 6260 * GEAR_RATIO, where="post",
               color="k", lw=1, ls="--", label="coppia richiesta")
    ax[1].set_ylabel("Nm"); ax[1].set_title("Coppia alla ruota posteriore", loc="left")
    vv = w(v)
    ax[2].step(vv.t - EVENT, vv.vcu_apps_pct, where="post", color="#2ca02c", label="APPS %")
    ax[2].step(vv.t - EVENT, vv.vcu_brake_pct, where="post", color="#ff7f0e", label="freno % (≈9 % = rilasciato)")
    ax[2].set_ylabel("%"); ax[2].set_title("Pedali", loc="left")
    for a in ax:
        a.axvline(0, color="#d62728", ls=":", lw=1.2)
        a.grid(alpha=0.3)
        a.legend(fontsize=8, loc="upper right")
    ax[0].annotate("ruota post. SX ferma\na freno rilasciato", xy=(0, 2), xytext=(1.5, 35), fontsize=9,
                   arrowprops=dict(arrowstyle="->", color="#d62728"), color="#d62728")
    ax[1].annotate("coppia piena,\nruota SX non gira", xy=(2.0, 140), xytext=(4.5, 95), fontsize=9,
                   arrowprops=dict(arrowstyle="->", color="#d62728"), color="#d62728")
    ax[-1].set_xlabel("secondi dal blocco (14/11/2026 12:33:57.6)")
    fig.suptitle("FE-02 – blocco riduttore posteriore sinistro, 14/11/2026", fontsize=13)
    fig.tight_layout()
    out = ROOT / "reports" / "figures" / "gearbox_failure_2026-11-14.png"
    fig.savefig(out, dpi=110)
    print("wrote", out)


if __name__ == "__main__":
    main()
