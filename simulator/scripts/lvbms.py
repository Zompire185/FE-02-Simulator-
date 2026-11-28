#!/usr/bin/env python3
"""Decode the LV battery BMS serial logs (branch lv-bms-logs) and relate them to the CAN runs.

    ./scripts/fetch_data.sh && python3 scripts/analyze.py   # CAN runs first (out/)
    python3 scripts/lvbms.py

Outputs
    out/lvbms/<date>.csv                 every distinct BMS reading (not committed)
    reports/lvbms_runs_<date>.csv        per CAN run: LV pack V / cell min / spread / current / temp / SOC
    reports/figures/lvbms_<date>.png     the day, with the CAN runs shaded

Clock: the LV BMS logger runs on the same laptop as the on-car CAN logger, so the time bases agree.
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
from fe02can.lvbms import load_days, N_CELLS, CAPACITY_AH, CURRENT_OFFSET_A  # noqa: E402
from fe02can.runs import day_runs  # noqa: E402

CELL_COLORS = plt.cm.viridis(np.linspace(0, 0.9, N_CELLS))


def main():
    days = load_days(ROOT / "data" / "lvbms")
    if not days:
        sys.exit("no LV BMS logs in data/lvbms - run ./scripts/fetch_data.sh")
    (ROOT / "out" / "lvbms").mkdir(parents=True, exist_ok=True)
    for date, df in days.items():
        df.to_csv(ROOT / "out" / "lvbms" / f"{date}.csv", index=False, float_format="%.13g")
        runs = day_runs(ROOT / "out", date) if (ROOT / "out").exists() else []

        rows = []
        for r in runs:
            w = df[(df.t >= r.t0) & (df.t <= r.t1)]
            if w.empty:
                continue
            rows.append({
                "run": r.number, "start": r.ts.t.iloc[0], "dynamic": r.dynamic,
                "pack_V_start": round(w.pack_V.iloc[:20].median(), 2), "pack_V_end": round(w.pack_V.iloc[-20:].median(), 2),
                "pack_V_min": round(w.pack_V.min(), 2),
                "cell_min_V": round(w.cell_min_V.min(), 3), "cell_spread_mV_max": round(w.cell_spread_mV.max(), 0),
                "current_A_mean": round(w.current_A.mean(), 2), "current_A_max": round(w.current_A.max(), 2),
                "Ah_used": round(w.ah_used.iloc[-1] - w.ah_used.iloc[0], 3),
                "pct_of_capacity": round(100 * (w.ah_used.iloc[-1] - w.ah_used.iloc[0]) / CAPACITY_AH, 2),
                "temp_max_C": round(w.temp_max_C.max(), 2),
                "soc_start": w.soc_pct.dropna().iloc[0] if w.soc_pct.notna().any() else np.nan,
                "soc_end": w.soc_pct.dropna().iloc[-1] if w.soc_pct.notna().any() else np.nan,
            })
        if rows:
            tab = pd.DataFrame(rows)
            tab["start"] = pd.to_datetime(tab.start, unit="s", utc=True).dt.tz_convert("Europe/Rome").dt.strftime("%H:%M:%S")
            tab.to_csv(ROOT / "reports" / f"lvbms_runs_{date}.csv", index=False)

        t = pd.to_datetime(df.t, unit="s", utc=True).dt.tz_convert("Europe/Rome").dt.tz_localize(None)
        gap = np.r_[False, np.diff(df.t.to_numpy()) > 10]
        fig, axes = plt.subplots(4, 1, figsize=(14, 10), sharex=True)
        ax = axes[0]
        for i in range(1, N_CELLS + 1):
            ax.plot(t, df[f"cell_{i}_V"].where(~gap), lw=0.8, color=CELL_COLORS[i - 1], label=f"cella {i}")
        ax.set_ylabel("V"); ax.set_title("Tensione celle LV", loc="left", fontsize=11)
        ax.legend(fontsize=7, ncol=8, loc="lower left")
        ax = axes[1]
        ax.plot(t, df.current_A.where(~gap), lw=0.8, color="#d62728")
        ax.set_ylabel("A"); ax.set_title("Corrente LV (scarica)", loc="left", fontsize=11)
        ax = axes[2]
        ax.plot(t, df.temp_max_C.where(~gap), lw=1, color="#ff7f0e", label="max (sensori 1-24)")
        ax.plot(t, df.temp_min_C.where(~gap), lw=1, color="#1f77b4", label="min")
        ax.set_ylabel("°C"); ax.set_title("Temperatura LV", loc="left", fontsize=11); ax.legend(fontsize=8, loc="upper left")
        ax = axes[3]
        ax.plot(t, df.soc_pct.where(~gap), lw=1, color="k")
        ax.set_ylabel("%"); ax.set_title("SOC LV (stima BMS)", loc="left", fontsize=11)
        for ax in axes:
            ax.grid(alpha=0.3)
            for r in runs:
                a = pd.Timestamp(r.t0, unit="s", tz="UTC").tz_convert("Europe/Rome").tz_localize(None)
                b = pd.Timestamp(r.t1, unit="s", tz="UTC").tz_convert("Europe/Rome").tz_localize(None)
                ax.axvspan(a, b, color="#2a78d6" if r.dynamic else "#898781", alpha=0.10 if r.dynamic else 0.05, lw=0)
            for tr in df.t[df.bms_restart == 1]:
                ax.axvline(pd.Timestamp(tr, unit="s", tz="UTC").tz_convert("Europe/Rome").tz_localize(None),
                           color="#d03b3b", ls="--", lw=1)
        axes[-1].xaxis.set_major_formatter(matplotlib.dates.DateFormatter("%H:%M"))
        axes[-1].set_xlabel("ora (CET) · area blu = run CAN in movimento, grigia = run statico · tratteggio rosso = riavvio BMS LV")
        fig.suptitle(f"FE-02 BMS LV (8 celle) – {date}", fontsize=13)
        fig.tight_layout()
        fig.savefig(ROOT / "reports" / "figures" / f"lvbms_{date}.png", dpi=110)
        plt.close(fig)
        on = df.current_A > 2
        dt = np.r_[np.diff(df.t.to_numpy()), 0]
        dt[dt > 10] = 0
        on_h = dt[on.to_numpy()].sum() / 3600
        i_on = df.current_A[on].mean()
        print(f"{date}: {len(df)} readings, {len(rows)} CAN runs with LV data; "
              f"{df.ah_used.iloc[-1]:.2f} Ah over the day ({df.capacity_used_pct.iloc[-1]:.1f} % of {CAPACITY_AH:.0f} Ah), "
              f"car on {on_h:.2f} h at {i_on:.1f} A -> {CAPACITY_AH / i_on:.1f} h from full at that load")


if __name__ == "__main__":
    main()
