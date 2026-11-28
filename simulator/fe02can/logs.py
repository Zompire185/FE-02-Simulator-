"""Reading FE-02 CAN log sessions.

Every session directory produced by the logger / telemetry receiver contains

* ``all_buses.log``  - candump format: ``(epoch_s) canX ID#HEXDATA``
* ``savvycan.csv``   - same frames in SavvyCAN CSV format (not used here)
* ``session.json``   - start/stop time, frame counters, telemetry packet loss
* ``bus_errors.txt`` - error frames (empty in every session recorded so far)
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd


@dataclass
class Session:
    name: str
    path: Path
    side: str                       # "vehicle" (on-car logger) or "pit" (telemetry receiver)
    meta: dict = field(default_factory=dict)
    frames: pd.DataFrame | None = None  # columns: t, bus, id, dlc, b0..b7

    @property
    def n_frames(self) -> int:
        return 0 if self.frames is None else len(self.frames)

    @property
    def duration_s(self) -> float:
        if not self.n_frames:
            return 0.0
        return float(self.frames.t.iloc[-1] - self.frames.t.iloc[0])


def read_candump(path: Path) -> pd.DataFrame:
    """Parse a candump ``-L`` style log into one row per frame.

    Returns columns ``t`` (float epoch seconds), ``bus`` (str), ``id`` (int),
    ``dlc`` (int) and ``b0``..``b7`` (uint8, zero padded).
    """
    raw = pd.read_csv(path, sep=" ", header=None, names=["t", "bus", "frame"],
                      dtype={"t": str, "bus": str, "frame": str}, engine="c")
    if raw.empty:
        return pd.DataFrame(columns=["t", "bus", "id", "dlc"] + [f"b{i}" for i in range(8)])
    t = raw.t.str.slice(1, -1).astype(float).to_numpy()
    parts = raw.frame.str.split("#", n=1, regex=False, expand=True)
    idpart, data = parts[0], parts[1].fillna("")
    ids = idpart.map(lambda s: int(s, 16)).to_numpy()
    dlc = (data.str.len() // 2).to_numpy()
    padded = data.str.ljust(16, "0").str.slice(0, 16)
    by = np.frombuffer(bytes.fromhex("".join(padded)), dtype=np.uint8).reshape(-1, 8)
    df = pd.DataFrame({"t": t, "bus": raw.bus.to_numpy(), "id": ids, "dlc": dlc})
    for i in range(8):
        df[f"b{i}"] = by[:, i]
    return df.sort_values("t", kind="stable").reset_index(drop=True)


def load_session(path: Path, side: str) -> Session:
    path = Path(path)
    meta = {}
    if (path / "session.json").exists():
        meta = json.loads((path / "session.json").read_text())
    s = Session(name=path.name, path=path, side=side, meta=meta)
    log = path / "all_buses.log"
    if log.exists() and log.stat().st_size > 0:
        s.frames = read_candump(log)
    return s


def discover_sessions(data_dir: Path) -> list[Session]:
    """Find all session directories under ``data/vehicle`` and ``data/pit``."""
    data_dir = Path(data_dir)
    out = []
    for side in ("vehicle", "pit"):
        root = data_dir / side
        if not root.exists():
            continue
        for p in sorted(root.iterdir()):
            if p.is_dir() and (p / "session.json").exists():
                out.append(load_session(p, side))
    return out


# ----------------------------------------------------------------------------- cleaning
def mark_retransmissions(frames: pd.DataFrame, max_dt: float = 0.0008) -> np.ndarray:
    """True for frames that are back-to-back repeats of the previous frame with the same
    ID and payload (< ``max_dt`` apart, i.e. ~1 frame time at 500 kbit/s).

    These are automatic CAN retransmissions after an ACK/bit error: the logger and the
    telemetry receiver are listen-only, so they record every attempt. Only the first copy
    is a new message.
    """
    dup = np.zeros(len(frames), dtype=bool)
    cols = ["bus", "id"] + [f"b{i}" for i in range(8)]
    for _, g in frames.groupby(["bus", "id"], sort=False):
        t = g.t.to_numpy()
        b = g[cols[2:]].to_numpy()
        same = (np.diff(t) < max_dt) & (b[1:] == b[:-1]).all(axis=1)
        dup[g.index.to_numpy()[1:][same]] = True
    return dup


def find_runs(frames: pd.DataFrame, gap_s: float = 2.0) -> pd.DataFrame:
    """Split a session into continuous runs (no gap > ``gap_s`` on the whole log) and flag
    runs produced by the telemetry sender's simulator. Signature: whole batches of frames
    with different IDs share the *same* timestamp (real hardware frames are serialised on
    the bus, so consecutive frames are always >= ~0.1 ms apart)."""
    t = frames.t.to_numpy()
    br = np.where(np.diff(t) > gap_s)[0]
    starts, ends = np.r_[0, br + 1], np.r_[br, len(t) - 1]
    rows = []
    for a, b in zip(starts, ends):
        tt = t[a:b + 1]
        same_ts = float((np.diff(tt) < 1e-6).mean()) if len(tt) > 1 else 0.0
        rows.append({"start_idx": a, "end_idx": b, "t_start": tt[0], "t_end": tt[-1],
                     "frames": len(tt), "same_timestamp_frac": same_ts,
                     "synthetic": bool(len(tt) > 100 and same_ts > 0.5)})
    return pd.DataFrame(rows)


def clean(frames: pd.DataFrame) -> tuple[pd.DataFrame, dict]:
    """Drop simulator runs and CAN retransmission duplicates. Returns (frames, stats)."""
    runs = find_runs(frames)
    keep = np.ones(len(frames), dtype=bool)
    for r in runs.itertuples():
        if r.synthetic:
            keep[r.start_idx:r.end_idx + 1] = False
    dup = mark_retransmissions(frames)
    stats = {
        "synthetic_frames": int((~keep).sum()),
        "synthetic_s": float(sum(r.t_end - r.t_start for r in runs.itertuples() if r.synthetic)),
        "retransmitted_frames": int((dup & keep).sum()),
        "runs": runs,
    }
    return frames[keep & ~dup].reset_index(drop=True), stats
