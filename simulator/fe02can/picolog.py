"""Reader for PicoLog 6 capture files (``.picolog``) from the Pico TC-08 thermocouple logger.

File layout (reverse-engineered from PicoLog 6.3.0 files; not an official spec):

    <name>.picolog            POSIX tar archive containing
      metadata.json           capture settings: devices, channels, start/saved dates, time zone
      data-map.json.gz        list of [key, [blob, byte_offset, byte_length]]
                              key = "tc-08.<serial>.<channel>/<seconds per point>/<block start, epoch ms>"
      1.0.gz, 10.0.gz, ov.gz  gzipped blobs of big-endian float32 values; NaN = no sample

Level "1" holds the raw 1 s samples in blocks of 1000 points (4 bytes each). Levels 10/100/1000
are min/max overviews used by the PicoLog graph and are ignored here.
"""
from __future__ import annotations

import gzip
import json
import tarfile
from pathlib import Path

import numpy as np
import pandas as pd

# Channel names as configured in PicoLog on the TC-08 (serial A0066/874), all type K.
# Source: PicoLog "Channels & Axes" screenshot + team (12/11/2026): the four corner thermocouples
# are on the gearbox (riduttore) casings; ch7 is the brake line temperature (team, 15/11/2026;
# connected on 14/11, on 08/11 it was open - see OPTIONAL_CHANNELS); ch8 is not connected
# (None = not exported, but used as the open-channel reference).
# The capture files themselves still carry the default "Channel n" names.
# ch7: brake line of the rear-right wheel (team, 15/11/2026)
BRAKE_LINE = "Linea freno post. DX"

TC08_CHANNELS = {
    "ch1": "Riduttore Anteriore SX",
    "ch2": "Riduttore Anteriore DX",
    "ch3": "Riduttore Posteriore DX",
    "ch4": "Riduttore Posteriore SX",
    "ch5": "Scatola Servizi lato SX",
    "ch6": "Scatola Servizi lato DX",
    "ch7": BRAKE_LINE,
    "ch8": None,
}


OPEN_REF_CHANNEL = "ch8"          # never connected: reads the logger's cold-junction temperature
OPTIONAL_CHANNELS = ("ch7",)      # dropped from a capture where they just track OPEN_REF_CHANNEL


def _tracks_open_channel(v: np.ndarray, ref: np.ndarray, tol_c: float = 1.5, share: float = 0.98) -> bool:
    """True when a channel stays within tol_c of the open reference channel's offset almost all
    the time, i.e. it is an open input too (on 08/11 ch7 = ch8 - 0.5 degC all day)."""
    ok = np.isfinite(v) & np.isfinite(ref)
    if ok.sum() < 60:
        return False
    d = v[ok] - ref[ok]
    return bool((np.abs(d - np.median(d)) < tol_c).mean() >= share)


def read_picolog(path: Path, names: dict[str, str] | None = None) -> tuple[pd.DataFrame, dict]:
    """Return (samples, metadata).

    samples: columns ``t`` (epoch s, UTC) plus one column per connected channel, in degC, at the
    capture interval (1 s). Rows where every channel is NaN (logger not running) are dropped.
    Column names come from ``names`` (default ``TC08_CHANNELS``), else the file's description.
    """
    names = TC08_CHANNELS if names is None else names
    with tarfile.open(path) as tf:
        files = {m.name: tf.extractfile(m).read() for m in tf.getmembers() if m.isfile()}
    meta = json.loads(files["metadata.json"])
    dmap = json.loads(gzip.decompress(files["data-map.json.gz"]))

    blobs: dict[str, bytes] = {}
    chans: dict[str, list[tuple[int, np.ndarray]]] = {}
    for key, (blob, off, length) in dmap:
        ch, level, start = key.split(".")[-1].split("/")
        if level != "1":
            continue
        if blob not in blobs:
            blobs[blob] = gzip.decompress(files[blob])
        vals = np.frombuffer(blobs[blob][off:off + length], dtype=">f4").astype(float)
        chans.setdefault(ch, []).append((int(start), vals))

    descr = {}
    for dev in meta["devices"]["items"]:
        for k, v in dev.items():
            if isinstance(v, dict) and v.get("channelType") == "thermocouple":
                descr[v["channelIdentifier"]] = v.get("description", v["channelIdentifier"])

    series = {}
    for ch, parts in sorted(chans.items()):
        if ch in names and names[ch] is None and ch != OPEN_REF_CHANNEL:  # channel not connected
            continue
        parts.sort()
        t = np.concatenate([s / 1000 + np.arange(len(a)) for s, a in parts])
        v = np.concatenate([a for _, a in parts])
        key = "_open_ref" if ch == OPEN_REF_CHANNEL else names.get(ch, descr.get(ch, ch))
        series[key] = pd.Series(v, index=np.round(t, 3))
    df = pd.DataFrame(series)
    df = df.dropna(how="all").sort_index()
    # Optional channels that only track the open reference channel on a given (CET) day are open
    # inputs that day: blank them per day (one capture can span several test days, e.g. the
    # 14/11 file continues the 08/11 capture, with ch7 open on 08/11 and connected on 14/11).
    meta["dropped_open_channels"] = {}
    if "_open_ref" in df:
        day = pd.to_datetime(df.index, unit="s", utc=True).tz_convert("Europe/Rome").strftime("%Y-%m-%d")
        for ch in OPTIONAL_CHANNELS:
            col = names.get(ch, ch)
            if col not in df:
                continue
            for d in np.unique(day):
                m = day == d
                if _tracks_open_channel(df.loc[m, col].to_numpy(), df.loc[m, "_open_ref"].to_numpy()):
                    df.loc[m, col] = np.nan
                    meta["dropped_open_channels"].setdefault(d, []).append(ch)
        df = df.drop(columns="_open_ref")
        df = df.dropna(how="all")
        df = df.loc[:, df.notna().any()]
    df.index.name = "t"
    return df.reset_index(), meta


def load_captures(folder: Path) -> dict[str, pd.DataFrame]:
    """Read every .picolog in ``folder`` and return {YYYY-MM-DD (CET): samples}.

    PicoLog saves a running capture repeatedly (e.g. a morning save and an afternoon save of
    the same capture), so captures are merged and duplicate timestamps dropped.
    """
    frames = []
    for f in sorted(Path(folder).glob("*.picolog")):
        df, meta = read_picolog(f)
        df["source"] = f.name
        frames.append(df)
    if not frames:
        return {}
    allf = pd.concat(frames).sort_values(["t", "source"]).drop_duplicates("t", keep="last")
    local = pd.to_datetime(allf.t, unit="s", utc=True).dt.tz_convert("Europe/Rome")
    allf.insert(1, "time_local", local.dt.strftime("%Y-%m-%d %H:%M:%S"))
    days = local.dt.strftime("%Y-%m-%d")
    return {d: g.loc[:, g.notna().any()].reset_index(drop=True) for d, g in allf.groupby(days)}
