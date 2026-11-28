"""Split decoded sessions of a test day into numbered runs.

Works only from the decoded output of ``scripts/analyze.py`` (``out/<side>/<session>/``),
so it does not need the raw logs. The same numbering is used by the telemetry page
(``scripts/build_telemetry_page.py``) and the filled test sheet (``scripts/fill_test_sheet.py``).

A *run* is a continuous segment of logged data (no gap > 2 s) of at least ``MIN_RUN_S``
seconds. Runs are numbered 1..n per test day in time order, vehicle-side and pit-side logs
together. When the same stretch is recorded by both loggers (> 50 % time overlap), the
vehicle-side copy is kept (no telemetry loss). A run is *dynamic* when the car moved
(front-wheel speed > ``MOVING_KMH``).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

from .analysis import node_dropouts, wheel_events

MIN_RUN_S = 20.0
MOVING_KMH = 5.0


@dataclass
class Run:
    number: int
    side: str
    session: str
    path: Path                     # out/<side>/<session>
    ts: pd.DataFrame               # 10 Hz slice of timeseries_10Hz.csv
    t0: float
    t1: float
    dynamic: bool
    _decoded: dict | None = field(default=None, repr=False)

    @property
    def duration_s(self) -> float:
        return len(self.ts) / 10

    def decoded(self) -> dict[str, pd.DataFrame]:
        """Every decoded frame of every message, cut to this run (cached)."""
        if self._decoded is None:
            self._decoded = {}
            for f in sorted(self.path.glob("*.csv")):
                if f.name == "timeseries_10Hz.csv":
                    continue
                d = pd.read_csv(f)
                d = d[(d.t >= self.t0 - 0.05) & (d.t <= self.t1 + 0.05)].reset_index(drop=True)
                if len(d):
                    self._decoded[f.stem] = d
        return self._decoded

    # --- events -------------------------------------------------------------
    def inverter_faults(self) -> list[float]:
        """Epoch times where any inverter's Error bit rises (one entry per simultaneous trip)."""
        times = []
        for i in (1, 2, 3, 4):
            a = self.decoded().get(f"AMK{i}_ActualValues1")
            if a is None or f"inv{i}_Error" not in a:
                continue
            e = a[f"inv{i}_Error"].to_numpy()
            times += list(a.t.to_numpy()[np.flatnonzero(np.diff(np.r_[e[:1], e]) == 1)])
        times.sort()
        out = []
        for t in times:  # merge inverters that trip within 0.5 s of each other
            if not out or t - out[-1] > 0.5:
                out.append(t)
        return out

    def fault_codes(self) -> dict[float, list[int]]:
        out = {}
        for tf in self.inverter_faults():
            codes = set()
            for i in (1, 2, 3, 4):
                a = self.decoded().get(f"AMK{i}_ActualValues2")
                if a is not None:
                    w = a[(a.t > tf) & (a.t < tf + 0.5)][f"inv{i}_error_info"]
                    codes |= {int(c) for c in w if c}
            out[tf] = sorted(codes)
        return out

    def wheel_events(self) -> pd.DataFrame:
        return wheel_events(self.decoded()) if self.dynamic else pd.DataFrame()

    def vcu_dropouts(self) -> pd.DataFrame:
        d = self.decoded()
        if "VCU_Display" not in d or "AMK1_ActualValues1" not in d:
            return pd.DataFrame()
        frames = pd.concat([pd.DataFrame({"t": d["VCU_Display"].t, "id": 0x2FE}),
                            pd.DataFrame({"t": d["AMK1_ActualValues1"].t, "id": 0x283})]).sort_values("t")
        return node_dropouts(frames, 0x2FE, 0x283)


def test_days(out_dir: Path) -> list[str]:
    """Dates (YYYY-MM-DD) that have decoded sessions."""
    days = {p.name[:10] for side in ("vehicle", "pit") for p in (Path(out_dir) / side).glob("20??-??-??_*")}
    return sorted(days)


def day_runs(out_dir: Path, date: str) -> list[Run]:
    out_dir = Path(out_dir)
    cands = []
    for side in ("vehicle", "pit"):
        for sess in sorted((out_dir / side).glob(f"{date}_*")):
            f = sess / "timeseries_10Hz.csv"
            if not f.exists():
                continue
            ts = pd.read_csv(f)
            if "run" not in ts:
                continue
            for _, g in ts[ts.run >= 0].groupby("run"):
                if len(g) < MIN_RUN_S * 10:
                    continue
                g = g.reset_index(drop=True)
                moving = "veh_speed_kmh" in g and g.veh_speed_kmh.max() > MOVING_KMH
                cands.append(Run(0, side, sess.name, sess, g, float(g.t.iloc[0]), float(g.t.iloc[-1]), bool(moving)))
    # drop pit-side copies of stretches the vehicle logger also recorded
    keep = []
    for r in cands:
        dup = False
        if r.side == "pit":
            for o in cands:
                if o.side == "vehicle":
                    ov = min(r.t1, o.t1) - max(r.t0, o.t0)
                    if ov > 0.5 * min(r.t1 - r.t0, o.t1 - o.t0):
                        dup = True
                        break
        if not dup:
            keep.append(r)
    keep.sort(key=lambda r: r.t0)
    for k, r in enumerate(keep, 1):
        r.number = k
    return keep
