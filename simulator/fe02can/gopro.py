"""GoPro telemetry (GPMF) exported to JSON by gopro-telemetry / GoPro Telemetry Extractor.

Input: ``<clip>_telemetry.json`` (or ``<clip>_gps_data.json``, or ``<clip>_track.gpx``), layout
    {"1": {"streams": {"GPS5": {"samples": [{"date": ISO UTC, "GPS (Lat.) [deg]", "GPS (Long.) [deg]",
                                             "GPS (2D speed) [m/s]", "fix", "precision" (= HDOP x 100)}, ...]},
                       "ACCL": {...}, "GYRO": {...}}, "device name": "HERO8 Black"}}

GPS5 runs at ~18 Hz, ACCL/GYRO at ~200 Hz (camera axes: depend on how the camera is mounted).
GPS time is UTC from the satellites. The CAN logger clock is not synced to it, so ``align``
fits the offset by matching GPS speed to the undriven front wheel speed (on 14/11/2026 the
logger clock was 1.44 s behind GPS time, RMS speed error 0.11 m/s).
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

_EPOCH = pd.Timestamp("1970-01-01", tz="UTC")


def _samples(streams: dict, name: str) -> pd.DataFrame:
    s = streams.get(name, {}).get("samples", [])
    df = pd.DataFrame(s)
    if df.empty:
        return df
    df["t"] = (pd.to_datetime(df["date"], utc=True) - _EPOCH).dt.total_seconds()
    return df.drop(columns=["date", "cts"], errors="ignore")


def read_clip(path: Path) -> dict:
    """Return {"clip", "device", "gps": DataFrame[t, lat, lon, alt, v_ms, hdop, fix], "accl", "gyro"}.
    t = epoch seconds, GPS (UTC) time base."""
    d = json.loads(Path(path).read_text())
    dev = next(iter(d.values()))
    st = dev.get("streams", {})
    g = _samples(st, "GPS5")
    if not g.empty:
        g = g.rename(columns={"GPS (Lat.) [deg]": "lat", "GPS (Long.) [deg]": "lon", "GPS (Alt.) [m]": "alt",
                              "GPS (2D speed) [m/s]": "v_ms", "GPS (3D speed) [m/s]": "v3_ms"})
        g["hdop"] = g.get("precision", np.nan) / 100
        g = g[(g.get("fix", 3) >= 2)][["t", "lat", "lon", "alt", "v_ms", "hdop"]].sort_values("t")
    clip = Path(path).name.split("_")[0]
    if "-" in clip:                            # uploads may carry a prefix: "abcd1234-GH010120"
        clip = clip.split("-")[-1]
    return {"clip": clip, "device": dev.get("device name", ""), "gps": g.reset_index(drop=True),
            "accl": _samples(st, "ACCL"), "gyro": _samples(st, "GYRO")}


def read_gpx(path: Path) -> dict:
    """GPX written by gopro-telemetry: <trkpt lat lon><time><hdop><cmt>... 2dSpeed: v ...</cmt>."""
    import re
    import xml.etree.ElementTree as ET
    ns = {"g": "http://www.topografix.com/GPX/1/1"}
    root = ET.parse(path).getroot()
    rows = []
    for p in root.iterfind(".//g:trkpt", ns):
        cmt = p.findtext("g:cmt", "", ns)
        m = re.search(r"2dSpeed:\s*([-\d.eE]+)", cmt)
        rows.append((p.findtext("g:time", None, ns), float(p.get("lat")), float(p.get("lon")),
                     float(p.findtext("g:ele", "nan", ns)), float(m.group(1)) if m else np.nan,
                     float(p.findtext("g:hdop", "nan", ns))))
    g = pd.DataFrame(rows, columns=["date", "lat", "lon", "alt", "v_ms", "hdop"]).dropna(subset=["date"])
    g["t"] = (pd.to_datetime(g["date"], utc=True) - _EPOCH).dt.total_seconds()
    g = g[["t", "lat", "lon", "alt", "v_ms", "hdop"]].sort_values("t").drop_duplicates("t")
    name = root.findtext(".//g:trk/g:name", "", ns) or Path(path).stem.split("_")[0].split("-")[-1]
    return {"clip": name, "device": root.findtext(".//g:trk/g:src", "", ns), "gps": g.reset_index(drop=True),
            "accl": pd.DataFrame(), "gyro": pd.DataFrame()}


def load_clips(*folders: Path) -> list[dict]:
    """Every GoPro clip in ``folders`` (one per clip name; *_telemetry.json preferred)."""
    by_clip: dict[str, Path] = {}
    files = [f for folder in folders if Path(folder).is_dir() for f in sorted(Path(folder).glob("*.json"))]
    for f in files:
        if not (f.name.endswith("_telemetry.json") or f.name.endswith("_gps_data.json")):
            continue
        clip = f.name.split("_")[0].split("-")[-1]
        if clip not in by_clip or f.name.endswith("_telemetry.json"):
            by_clip[clip] = f
    clips = [read_clip(f) for f in by_clip.values()]
    have = {c["clip"] for c in clips}
    for folder in folders:                     # GPX only where no JSON export of the clip exists
        if not Path(folder).is_dir():
            continue
        for f in sorted(Path(folder).glob("*.gpx")):
            clip = f.name.split("_")[0].split("-")[-1]
            if clip not in have:
                clips.append(read_gpx(f)); have.add(clip)
    return clips


def align(gps: pd.DataFrame, t_can: np.ndarray, v_can_ms: np.ndarray, search_s: float = 30.0,
          step: float = 0.02) -> tuple[float, float] | None:
    """Offset (s) to add to GPS time to get CAN-logger time, and the RMS speed error (m/s).
    Fitted over the overlap by least squares between GPS speed and the front wheel speed."""
    ok = np.isfinite(v_can_ms)
    t_can, v_can_ms = np.asarray(t_can)[ok], np.asarray(v_can_ms)[ok]
    if len(gps) < 50 or len(t_can) < 50:
        return None
    lo, hi = gps.t.iloc[0] - search_s, gps.t.iloc[-1] + search_s
    m = (t_can >= lo) & (t_can <= hi)
    if m.sum() < 50 or np.nanmax(v_can_ms[m]) < 3:
        return None
    grid = np.arange(max(lo, t_can[m][0]), min(hi, t_can[m][-1]), 0.05)
    vc = np.interp(grid, t_can, v_can_ms)
    best = None
    for off in np.arange(-search_s, search_s, step):
        vg = np.interp(grid, gps.t + off, gps.v_ms, left=np.nan, right=np.nan)
        k = np.isfinite(vg)
        if k.sum() < 200 or vg[k].max() < 3:
            continue
        e = float(np.mean((vg[k] - vc[k]) ** 2))
        if best is None or e < best[0]:
            best = (e, float(off))
    if best is None or best[0] > 1.0:          # > 1 m/s RMS: not the same drive
        return None
    return round(best[1], 2), round(best[0] ** 0.5, 3)


# Start/finish line of the test area (Ferrara, 2026): the main straight, 40 m north of the
# centre of the area, crossed northbound. Chosen because every GoPro clip of 08/11 and 14/11
# crosses it once per lap (the loop and both hairpins are south/north of it).
TRACK_LAT0, TRACK_LON0 = 44.83277, 11.597589
GATE_Y_M = 40.0
MIN_LAP_S = 10.0


def track_xy(lat, lon):
    """Local metres (x east, y north) from the centre of the test area."""
    lat = np.asarray(lat, float); lon = np.asarray(lon, float)
    k = np.cos(np.radians(TRACK_LAT0)) * 111320
    return (lon - TRACK_LON0) * k, (lat - TRACK_LAT0) * 111320


def find_laps(t, lat, lon, v_kmh) -> list[dict]:
    """Laps of a run from its GPS track on a regular grid: one lap = between two northbound
    crossings of the start/finish line (y = GATE_Y_M) while moving. Returns
    [{"n", "t0", "t1", "time_s", "dist_m", "vmax"}]; the part before the first and after the
    last crossing (out-/in-lap) is not a lap."""
    t = np.asarray(t, float)
    _, y = track_xy(lat, lon)
    v = np.asarray(v_kmh, float)
    ok = np.isfinite(y) & np.isfinite(v)
    cross = []
    for i in range(1, len(t)):
        if ok[i] and ok[i - 1] and y[i - 1] < GATE_Y_M <= y[i] and v[i] > 10:
            tc = t[i - 1] + (GATE_Y_M - y[i - 1]) / (y[i] - y[i - 1]) * (t[i] - t[i - 1])
            if not cross or tc - cross[-1] >= MIN_LAP_S:
                cross.append(tc)
    laps = []
    for n, (a, b) in enumerate(zip(cross[:-1], cross[1:]), 1):
        m = (t >= a) & (t <= b) & ok
        if m.sum() < 20:
            continue
        dt = float(np.median(np.diff(t)))
        laps.append({"n": n, "t0": round(a, 2), "t1": round(b, 2), "time_s": round(b - a, 2),
                     "dist_m": round(float(np.nansum(v[m]) / 3.6 * dt), 0), "vmax": round(float(np.nanmax(v[m])), 1)})
    return laps
