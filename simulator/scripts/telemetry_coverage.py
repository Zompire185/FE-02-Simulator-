#!/usr/bin/env python3
"""How much of the on-car CAN log reached the pits over the telemetry link.

For every pit-side session that overlaps a vehicle-side session in data/, match the frames
(the telemetry forwards the car logger's timestamps) and write
    reports/telemetry_coverage_<pit session>.csv      per CAN ID: frames on car / in pit / % received
and print the missing stretches and the coverage per run.
"""
from __future__ import annotations

import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from fe02can.logs import load_session  # noqa: E402
from fe02can.analysis import telemetry_coverage  # noqa: E402
from fe02can.runs import day_runs  # noqa: E402

CET = timezone(timedelta(hours=1))


def hm(t):
    return datetime.fromtimestamp(t, CET).strftime("%H:%M:%S")


def main():
    data = ROOT / "data"
    veh = [load_session(p, "vehicle") for p in sorted((data / "vehicle").glob("20*")) if (p / "all_buses.log").exists()]
    veh = [s for s in veh if s.n_frames]
    for pdir in sorted((data / "pit").glob("20*")):
        pit = load_session(pdir, "pit")
        if not pit.n_frames:
            continue
        p0, p1 = pit.frames.t.min(), pit.frames.t.max()
        for v in veh:
            v0, v1 = v.frames.t.min(), v.frames.t.max()
            if min(p1, v1) - max(p0, v0) < 60:
                continue
            vf = v.frames[(v.frames.t >= p0 - 1) & (v.frames.t <= p1 + 1)].reset_index(drop=True)
            tab, rx = telemetry_coverage(vf, pit.frames)
            out = ROOT / "reports" / f"telemetry_coverage_{pit.name}.csv"
            tab.to_csv(out, index=False)
            print(f"pit {pit.name} vs vehicle {v.name}: {100 * rx.mean():.2f} % of car frames received -> {out.name}")
            ref = vf.id.value_counts().idxmax()           # densest ID (100 Hz AMK) for gap statistics
            g = vf[vf.id == ref]
            t, ok = g.t.to_numpy(), rx[g.index.to_numpy()]
            e = np.flatnonzero(np.diff(np.r_[1, ok.astype(int), 1]))
            gaps = [(t[a], t[min(b, len(t) - 1)] - t[a]) for a, b in zip(e[::2], e[1::2])]
            if gaps:
                L = np.array([d for _, d in gaps])
                ts, mx = max(gaps, key=lambda x: x[1])
                print(f"  missing stretches: {len(L)}, median {np.median(L):.2f} s, longest {mx:.1f} s at {hm(ts)}")
            meta = pit.meta
            if meta.get("lost_packets") is not None:
                tot = meta["received_packets"] + meta["lost_packets"]
                print(f"  receiver packet counter: {meta['lost_packets']} of {tot} UDP packets lost "
                      f"({100 * meta['lost_packets'] / tot:.1f} %)")
            date = v.name[:10]
            if (ROOT / "out").exists():
                for r in day_runs(ROOT / "out", date):
                    m = ((vf.t >= r.t0) & (vf.t <= r.t1)).to_numpy()
                    if m.any():
                        print(f"  run {r.number:2d} {hm(r.t0)} {'driving' if r.dynamic else 'static '}: {100 * rx[m].mean():5.1f} % received")


if __name__ == "__main__":
    main()
