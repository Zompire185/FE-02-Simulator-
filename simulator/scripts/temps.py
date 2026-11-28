#!/usr/bin/env python3
"""Decode the PicoLog TC-08 thermocouple captures (branch picolog-temperatures) and relate them to the CAN runs.

    ./scripts/fetch_data.sh && python3 scripts/analyze.py   # CAN runs first (out/)
    python3 scripts/temps.py

Outputs
    out/temps/<date>.csv                    1 Hz samples, all channels (not committed)
    reports/temps_runs_<date>.csv           per run: temperature at start / end / max per channel
    reports/figures/temps_<date>.png        the day, with the CAN runs shaded

Clock note: PicoLog uses the laptop clock, the CAN logs the logger/telemetry clocks. On 08/11 the
thermocouple heating follows the CAN pack power by ~6 s (cross-correlation), i.e. the clocks agree
to within a few seconds (part of that is sensor lag).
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
from fe02can.picolog import load_captures, TC08_CHANNELS, BRAKE_LINE  # noqa: E402
from fe02can.runs import day_runs  # noqa: E402

CORNERS = ["Riduttore Anteriore SX", "Riduttore Anteriore DX", "Riduttore Posteriore SX", "Riduttore Posteriore DX"]
BOX = ["Scatola Servizi lato SX", "Scatola Servizi lato DX"]
BRAKE = [BRAKE_LINE]
COLORS = ["#2a78d6", "#eb6834", "#1baf7a", "#eda100"]


def main():
    days = load_captures(ROOT / "data" / "temps")
    if not days:
        sys.exit("no .picolog files in data/temps - run ./scripts/fetch_data.sh")
    (ROOT / "out" / "temps").mkdir(parents=True, exist_ok=True)
    (ROOT / "reports" / "figures").mkdir(parents=True, exist_ok=True)
    for date, df in days.items():
        chans = [c for c in TC08_CHANNELS.values() if c and c in df]
        df.to_csv(ROOT / "out" / "temps" / f"{date}.csv", index=False, float_format="%.3f")
        runs = day_runs(ROOT / "out", date) if (ROOT / "out").exists() else []

        rows = []
        for r in runs:
            w = df[(df.t >= r.t0) & (df.t <= r.t1)]
            if w.empty:
                continue
            row = {"run": r.number, "start": r.ts.t.iloc[0], "dynamic": r.dynamic,
                   "coverage_pct": round(100 * len(w) / max(1, r.t1 - r.t0), 0)}
            for c in chans:
                s = w[c].dropna()
                if len(s):
                    row[f"{c} start"] = round(s.iloc[0], 1)
                    row[f"{c} end"] = round(s.iloc[-1], 1)
                    row[f"{c} max"] = round(s.max(), 1)
            rows.append(row)
        if rows:
            tab = pd.DataFrame(rows)
            tab["start"] = pd.to_datetime(tab.start, unit="s", utc=True).dt.tz_convert("Europe/Rome").dt.strftime("%H:%M:%S")
            tab.to_csv(ROOT / "reports" / f"temps_runs_{date}.csv", index=False)

        # figure: one panel per group, CAN runs shaded, gaps not bridged
        t = pd.to_datetime(df.t, unit="s", utc=True).dt.tz_convert("Europe/Rome").dt.tz_localize(None)
        gap = np.r_[False, np.diff(df.t.to_numpy()) > 5]
        groups = [(CORNERS, "Temperatura carcassa riduttori"), (BOX, "Scatola servizi")]
        if any(c in df for c in BRAKE):
            groups.insert(1, (BRAKE, "Linea freno posteriore destra"))
        fig, axes = plt.subplots(len(groups), 1, figsize=(14, 3.75 * len(groups)), sharex=True)
        for ax, (group, title) in zip(axes, groups):
            for c, col in zip(group, COLORS):
                if c in df:
                    y = df[c].where(~gap)
                    ax.plot(t, y, lw=1, color=col, label=c)
            last_label = -1e18
            for r in runs:
                a = pd.Timestamp(r.t0, unit="s", tz="UTC").tz_convert("Europe/Rome").tz_localize(None)
                b = pd.Timestamp(r.t1, unit="s", tz="UTC").tz_convert("Europe/Rome").tz_localize(None)
                ax.axvspan(a, b, color="#2a78d6" if r.dynamic else "#898781", alpha=0.10 if r.dynamic else 0.05, lw=0)
                if r.dynamic and ax is axes[0] and r.t0 - last_label > 900:
                    last_label = r.t0
                    ax.text(a, 1.0, f"Run {r.number}", transform=ax.get_xaxis_transform(), fontsize=8, va="bottom")
            ax.set_ylabel("°C")
            ax.set_title(title, loc="left", fontsize=11)
            ax.grid(alpha=0.3)
            ax.legend(fontsize=8, ncol=4, loc="upper left")
        axes[-1].xaxis.set_major_formatter(matplotlib.dates.DateFormatter("%H:%M"))
        axes[-1].set_xlabel("ora (CET) · area blu = run CAN in movimento, grigia = run statico")
        fig.suptitle(f"FE-02 PicoLog TC-08 (A0066/874, tipo K) – {date}", fontsize=13)
        fig.tight_layout()
        fig.savefig(ROOT / "reports" / "figures" / f"temps_{date}.png", dpi=110)
        plt.close(fig)
        print(f"{date}: {len(df)} samples, {len(rows)} CAN runs with temperature data")


if __name__ == "__main__":
    main()
