#!/usr/bin/env python3
"""Fill the team's FE-02 test-sheet workbook (FE_02_Test_sheets_v2.xlsx) with the values
available from the decoded CAN logs of a test day.

Usage:
    python3 scripts/fill_test_sheet.py <template.xlsx> <output.xlsx> [--date YYYY-MM-DD]

Only cells that can be backed by log data (or by the firmware / team-supplied vehicle
parameters) are written; everything else (weather, tyres, driver, setup...) is left blank.
openpyxl drops drawings, so the template's drawings (logo, shapes) are re-injected afterwards
and each generated "Run N" sheet gets its own copy of the Scheda Run logo.
"""
from __future__ import annotations

import copy
import re
import shutil
import sys
import zipfile
from datetime import datetime, timezone, timedelta
from pathlib import Path

import numpy as np
import openpyxl
import pandas as pd
from openpyxl.comments import Comment
from openpyxl.styles import Alignment

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from fe02can.analysis import detect_pulls  # noqa: E402
from fe02can.runs import day_runs  # noqa: E402
from fe02can.lvbms import CAPACITY_AH  # noqa: E402
from fe02can.picolog import BRAKE_LINE  # noqa: E402
from fe02can.vehicle import NM_AT_FULL_LIMIT, CAR_MASS_KG, DRIVER_MASS_KG, VEHICLE_MASS_KG  # noqa: E402
from fe02can.vehicle import GEAR_RATIO  # noqa: E402
from fe02can import gopro  # noqa: E402

CET = timezone(timedelta(hours=1))
AUTHOR = "fe02can (log CAN)"


def hm(t):
    return datetime.fromtimestamp(t, CET).strftime("%H:%M:%S")


def first_valid_max(df: pd.DataFrame, cols, settle_s: float = 10.0):
    """First plausible reading per column. AMK temperatures ramp up from -88 degC for several
    seconds after power-up, so readings in the first ``settle_s`` of a run are skipped."""
    d = df[df.t >= df.t.iloc[0] + settle_s]
    vals = []
    for c in cols:
        s = d[c].where(d[c] > 0).dropna()
        if len(s):
            vals.append(s.iloc[0])
    return max(vals) if vals else None


# ----------------------------------------------------------------------------- run table
def lv_window(lv: pd.DataFrame | None, t0: float, t1: float) -> dict:
    """LV BMS figures for a time window (start / end = median of first / last 20 readings)."""
    if lv is None:
        return {}
    w = lv[(lv.t >= t0) & (lv.t <= t1)].sort_values("t")
    if len(w) < 5:
        return {}
    dt = np.r_[np.diff(w.t.to_numpy()), 0]
    dt[dt > 10] = 0
    return {
        "lv_soc0": w.soc_pct.iloc[:20].median(), "lv_soc1": w.soc_pct.iloc[-20:].median(),
        "lv_v0": w.pack_V.iloc[:20].median(), "lv_v1": w.pack_V.iloc[-20:].median(),
        "lv_cmin0": w.cell_min_V.iloc[:20].median(), "lv_cmin1": w.cell_min_V.iloc[-20:].median(),
        "lv_t0": w.temp_max_C.dropna().iloc[:20].median() if w.temp_max_C.notna().any() else np.nan,
        "lv_t1": w.temp_max_C.dropna().iloc[-20:].median() if w.temp_max_C.notna().any() else np.nan,
        "lv_spread0": w.cell_spread_mV.iloc[:20].median(),
        "lv_wh": float((w.current_A * w.pack_V * dt).sum() / 3600),
    }


def build_runs(date: str) -> pd.DataFrame:
    """One row per run of the test day, numbered by fe02can.runs (same numbers as the
    telemetry page). Needs only the decoded data in out/."""
    rows = []
    motors = [f"inv{i}_T_motor_C" for i in range(1, 5)]
    invT = [f"inv{i}_T_inverter_C" for i in range(1, 5)]
    lvf = ROOT / "out" / "lvbms" / f"{date}.csv"
    lv = pd.read_csv(lvf) if lvf.exists() else None
    for run in day_runs(ROOT / "out", date):
        g = run.ts
        head, tail = g.head(30), g.tail(30)
        mt = g[motors].where(g[motors] > -40).max()
        P = g.bms_V_pack * g.bms_I_A
        e = run.wheel_events()
        drop = run.vcu_dropouts()
        tq = g["inv3_sp_torque_pos_raw"] if "inv3_sp_torque_pos_raw" in g else pd.Series(dtype=float)
        rows.append(dict(
            run=run.number, log=run.session, side=run.side, start=hm(run.t0), end=hm(run.t1), dur_s=run.duration_s,
            t0=run.t0, t1=run.t1,
            dynamic=run.dynamic, inv_on=bool(g.inv3_InverterOn.max() == 1),
            soc0=head.bms_SOC_pct.median(), soc1=tail.bms_SOC_pct.median(),
            v0=head.bms_V_pack.median(), v1=tail.bms_V_pack.median(),
            vmin0=head.bms_V_cell_min.median(), vmin1=tail.bms_V_cell_min.median(),
            vmin_run=g.bms_V_cell_min.min(), vmax0=head.bms_V_cell_max.median(),
            tc0=head.bms_T_max_C.median(), tc1=tail.bms_T_max_C.median(), tc_max=g.bms_T_max_C.max(),
            tm0=first_valid_max(g, motors), tm1=tail[motors].where(tail[motors] > -40).max().max(),
            tm_max=mt.max(), hot=int(mt.idxmax()[3]),
            tinv0=first_valid_max(g, invT), tinv1=tail[invT].max().max(),
            vmax=g.veh_speed_kmh.max(), ipk=g.bms_I_A.max(), ppk=P.max() / 1e3,
            e_kwh=float(np.nansum(P.clip(lower=0)) * 0.1 / 3.6e6),
            dist=float((g.veh_speed_kmh.fillna(0) / 3.6 * 0.1).sum()),
            apps=g.vcu_apps_pct.max(),
            tq=tq.max() if tq.notna().any() else np.nan,
            pulls=len(detect_pulls(g)) if run.dynamic else 0,
            rlock=int(((e.event == "lock") & (e.wheel > 2)).sum()) if len(e) else 0,
            flock=int(((e.event == "lock") & (e.wheel <= 2)).sum()) if len(e) else 0,
            spin=int((e.event == "spin").sum()) if len(e) else 0,
            faults=[hm(t) for t in run.inverter_faults()],
            vcu_drop=[f"{hm(x.t_start)} ({x.gap_s:.1f} s)" for x in drop.itertuples()],
            **lv_window(lv, run.t0, run.t1),
        ))
    return pd.DataFrame(rows)


def gopro_runs(date: str) -> dict:
    """{run number: GoPro info} for the runs a GoPro clip overlaps: clip, clock offset, GPS max speed
    and distance, laps (start/finish on the main straight, see fe02can.gopro.find_laps)."""
    clips = gopro.load_clips(ROOT / "data" / "gopro", ROOT / "gopro")
    out = {}
    if not clips:
        return out
    for run in day_runs(ROOT / "out", date):
        if not run.dynamic:
            continue
        g = run.ts
        t = g.t.to_numpy()
        for c in clips:
            gp = c["gps"]
            if gp.empty or gp.t.iloc[-1] < t[0] - 60 or gp.t.iloc[0] > t[-1] + 60:
                continue
            fit = gopro.align(gp, t, g.veh_speed_kmh.to_numpy() / 3.6)
            if fit is None:
                continue
            tg = gp.t.to_numpy() + fit[0]
            inside = (t >= tg[0]) & (t <= tg[-1])
            v = np.where(inside, np.interp(t, tg, gp.v_ms.to_numpy() * 3.6), np.nan)
            lat = np.where(inside, np.interp(t, tg, gp.lat.to_numpy()), np.nan)
            lon = np.where(inside, np.interp(t, tg, gp.lon.to_numpy()), np.nan)
            laps = gopro.find_laps(t, lat, lon, v)
            out[run.number] = dict(clip=c["clip"], offset=fit[0], rms=fit[1], cover=float(inside.mean()),
                                   t_from=hm(tg[0]), t_to=hm(tg[-1]),
                                   vmax=float(np.nanmax(v)), dist=float(np.nansum(v) / 3.6 * np.median(np.diff(t))),
                                   laps=laps)
            break
    return out


# Curated per-day text for the Sessione sheet (from REPORT.md). Days without an entry get an
# automatic summary built from the run table (auto_lessons).
DAY_NOTES = {
    "2026-11-08": {
        "obiettivi": "(dedotto dai log) Verifiche statiche HV / CAN e test APPS; prove dinamiche RWD con accelerazioni ripetute.",
        "imparato": ("• 3 fault INV3+INV4 (3587): la VCU smette di inviare i setpoint ~63 ms prima, senza ErrorReset.\n"
                     "• VCU assente da CAN2 5× per ~4.5 s (reset?) • Ruote POSTERIORI bloccano in frenata -> brake bias.\n"
                     "• Cella min 3.16 V a 74 A, motori post. 87.5 °C • Bug CAN: freno 0x2FE sempre 99 %, vel. GPS in m/s."),
        "nota": ("Trazione solo posteriore, anteriori trascinati fino a 12.6 krpm; R pacco ≈ 0.55 Ω; telemetria 10:40 e "
                 "primi 48 s delle 11:09 sono dati simulati."),
    },
    "2026-11-14": {
        "obiettivi": "(dedotto dai log) Prove dinamiche RWD: giri a bassa velocità e accelerazioni ripetute.",
        "imparato": ("• Nessun fault inverter. Bloccaggi post. molto ridotti (≈2/km contro ≈20/km del run 20 dell'08/11), sempre con freno > 60 %.\n"
                     "• VCU assente da CAN2 4× (fino a 8.5 s), sempre a inverter spenti: reset VCU / LV da verificare.\n"
                     "• Byte freno 0x2FE ora funziona (offset ≈9 % a pedale rilasciato) • Cella min 3.39 V a 63 A, motori post. 66 °C, riduttori 36 °C."),
        "nota": ("Log vettura 09:14-12:51 (dati CAN dalle 10:25); messaggio 0x1806E5F4 (stop caricatore) presente sul CAN2. "
                 "Nessun messaggio IMU (0x670/674/678) ancora."),
    },
}


def auto_lessons(runs: pd.DataFrame) -> str:
    dyn = runs[runs.dynamic]
    if dyn.empty:
        return "Nessun run in movimento nei log."
    faults = sum(len(f) for f in runs.faults)
    drops = sum(len(d) for d in runs.vcu_drop)
    return (f"• {len(dyn)} run in movimento, {dyn.dist.sum() / 1000:.1f} km, v max {dyn.vmax.max():.0f} km/h, "
            f"P max {dyn.ppk.max():.1f} kW.\n"
            f"• Fault inverter: {faults} · VCU assente da CAN2: {drops}× · bloccaggi post.: {int(dyn.rlock.sum())}, "
            f"pattinamenti: {int(dyn.spin.sum())}.\n"
            f"• Cella min {dyn.vmin_run.min():.2f} V, motori max {dyn.tm_max.max():.1f} °C.")


def anomalies(r) -> str:
    out = []
    for t in r.faults:
        out.append(f"{t}: INV3+INV4 in errore (ErrorInfo 3587) ~63 ms dopo lo stop dei setpoint VCU "
                   f"(0x188/0x189); APPS forzato a 0 nello stesso istante.")
    for d in r.vcu_drop:
        out.append(f"VCU assente su CAN2 alle {d}: BMS in ritrasmissione continua (bus CAN2 al 100 %).")
    if r.rlock or r.flock:
        out.append(f"Bloccaggi ruota in frenata: {r.rlock} posteriori, {r.flock} anteriori (rpm motore -> 0).")
    if r.spin:
        out.append(f"Pattinamento ruote posteriori: {r.spin} eventi (>30 % sopra la ruota ant.).")
    if r.dynamic and r.vmin_run < 3.4:
        out.append(f"Tensione cella min sotto carico {r.vmin_run:.2f} V.")
    return "\n".join(out) if out else "Nessuna anomalia rilevata nei log CAN."


def tick(text: str, option: str) -> str:
    """'□ ON     □ OFF' -> '□ ON     ☒ OFF' for option='OFF'."""
    return re.sub(r"□(\s*)" + re.escape(option), r"☒\1" + option, text, count=1)


def note(cell, text):
    cell.comment = Comment(text, AUTHOR, width=320, height=110)


# ----------------------------------------------------------------------------- fill
def fill(template: Path, out_tmp: Path, runs: pd.DataFrame, date: str):
    gp = gopro_runs(date)
    tf = ROOT / "out" / "temps" / f"{date}.csv"
    brake_line = None
    if tf.exists():
        tt = pd.read_csv(tf)
        if BRAKE_LINE in tt and tt[BRAKE_LINE].notna().any():
            brake_line = tt[["t", BRAKE_LINE]].dropna().rename(columns={BRAKE_LINE: "bl"})
    wf = ROOT / "reports" / f"wheel_torque_{date}.csv"
    wheel_torque = {}
    if wf.exists():
        w = pd.read_csv(wf)
        wheel_torque = w[w.wheel.str.contains("rear")].groupby("run").peak_Nm.max().to_dict()
    DATE = "/".join(reversed(date.split("-")))
    wb = openpyxl.load_workbook(template)
    for ws in wb.worksheets:
        ws._images = []  # original drawings are re-injected verbatim later

    # --- one "Run N" sheet per dynamic run, copied from the still-empty template
    tpl = wb["Scheda Run"]
    dyn = runs[runs.dynamic]
    run_sheets = []
    for r in dyn.itertuples():
        ws = wb.copy_worksheet(tpl)
        ws.title = f"Run {r.run}"
        ws.sheet_view.showGridLines = tpl.sheet_view.showGridLines
        ws.page_setup.orientation = tpl.page_setup.orientation
        ws.page_setup.fitToWidth = tpl.page_setup.fitToWidth
        ws.sheet_properties.pageSetUpPr = tpl.sheet_properties.pageSetUpPr
        ws.print_area = tpl.print_area
        ws.oddHeader = copy.copy(tpl.oddHeader)
        ws.oddFooter = copy.copy(tpl.oddFooter)
        ws.evenHeader = copy.copy(tpl.evenHeader)
        ws.evenFooter = copy.copy(tpl.evenFooter)
        ws.page_margins = copy.copy(tpl.page_margins)
        ws.print_options = copy.copy(tpl.print_options)
        ws.page_setup.paperSize = tpl.page_setup.paperSize
        ws.page_setup.fitToHeight = tpl.page_setup.fitToHeight
        ws.page_setup.scale = tpl.page_setup.scale
        run_sheets.append((ws, r))
    # place run sheets right after the template
    order = wb._sheets
    for ws, _ in run_sheets:
        order.remove(ws)
    idx = order.index(tpl) + 1
    for k, (ws, _) in enumerate(run_sheets):
        order.insert(idx + k, ws)

    # --- Sessione
    s = wb["Sessione"]
    s["F3"] = DATE
    r0 = runs.iloc[0]
    s["B7"] = float(r0.v0)
    note(s["B7"], f"Tensione pacco HV a riposo a inizio giornata (BMS 0x666/0x677, {r0.start[:5]}). Somma celle BMS, risoluzione 1 V.")
    s["B11"] = "AMK ×4 / AMK ×4 – RWD"
    note(s["B11"], "4 motori ruota AMK, inverter AMK nodi 1-2 (ant.) e 5-6 (post.). Attivi solo i posteriori (#define RWD).")
    s["F11"] = "VCU 2026_v1 (RWD) · BMS HV-2026"
    note(s["F11"], "Dal branch firmware: VCU FSC_VCU_2026_v1 (first_run.cpp), BMS-HV-2026-FINALE, Dashboard V3, PDU pdu5. "
                   "Attenzione: il BMS nel repo ha '#define charging' (TX CAN disabilitato) -> sulla vettura gira una build diversa.")
    s["F12"] = GEAR_RATIO
    note(s["F12"], "Rapporto fornito dal team. Coerente con i dati: raggio di rotolamento stimato 0.231 m "
                   "(diametro libero 474.6 mm @ 2 bar).")
    s["F18"] = "Pirelli 185/40-13 Slick (×4)"
    if gp:
        s["B4"] = f"Area test Ferrara ({gopro.TRACK_LAT0:.4f} N, {gopro.TRACK_LON0:.4f} E)"
        note(s["B4"], "Posizione dalla GPS della GoPro (HERO8). Nome del luogo da completare.")
        allL = [L for v in gp.values() for L in v["laps"]]
        lap_m = np.median([L["dist_m"] for L in allL]) if allL else np.nan
        s["F4"] = ("Rettilineo ≈130 m N-S, tornanti a sinistra alle due estremità + anello a S; senso antiorario"
                   + (f"; giro ≈{lap_m:.0f} m" if allL else ""))
        note(s["F4"], "Tracciato ricostruito dalla GPS GoPro (foglio 'Tracciato Pista'). Giro = tra due passaggi verso nord "
                      "sulla linea a 40 m a nord del centro del rettilineo.")
    s["B12"] = CAR_MASS_KG
    note(s["B12"], f"Dato del team (15/11/2026). Pilota {DRIVER_MASS_KG} kg -> totale {VEHICLE_MASS_KG:.1f} kg.")
    s["B20"] = DAY_NOTES.get(date, {}).get("obiettivi", "(dedotto dai log) Verifiche statiche e prove dinamiche RWD.")
    lines = ["Run (da log CAN)   Ora              Tipo        Note"]
    for r in runs.itertuples():
        kind = "dinamico" if r.dynamic else ("statico, inverter ON" if r.inv_on else "statico")
        extra = f"{r.pulls} accel., v max {r.vmax:.0f} km/h" if r.dynamic else ""
        lines.append(f"{r.run:>2}  {r.start}–{r.end}  {kind:<10}  {extra}")
    s["A22"] = "\n".join(lines)
    s["A22"].alignment = Alignment(wrap_text=True, vertical="top", horizontal="left")
    note(s["A22"], "Elenco dei segmenti di log continui (> 20 s). Mappa / regen / pilota non presenti nei log "
                   "(regen sempre OFF: coppia negativa = 0).")
    s["B33"] = DAY_NOTES.get(date, {}).get("imparato") or auto_lessons(runs)
    note(s["B33"], "Dettagli in REPORT.md e docs/CAN_MATRIX.md (repo FE-02-Data-Analysis)."
                   + (" " + DAY_NOTES[date]["nota"] if date in DAY_NOTES and DAY_NOTES[date].get("nota") else ""))
    s["B33"].alignment = Alignment(wrap_text=True, vertical="top", horizontal="left")
    LVNOTE = ("BMS LV (log seriale, branch lv-bms-logs). SOC = stima lineare del firmware sulla tensione media "
              "di cella (3,0 V = 0 %, 4,2 V = 100 %), non uno stato di carica reale.")
    if "lv_v0" in runs and runs.lv_v0.notna().any():
        s["F7"] = round(float(runs.lv_v0.dropna().iloc[0]), 2)
        note(s["F7"], f"Tensione pacco LV (somma 8 celle) a inizio giornata, {runs[runs.lv_v0.notna()].start.iloc[0][:5]}. " + LVNOTE)
        s["F8"] = CAPACITY_AH
        note(s["F8"], "Pacco LV 8S12P Samsung INR21700-40T (4,0 Ah nominali per cella) - dato del team.")
        if s["F9"].value in (None, ""):
            s["F9"] = '=IF(OR(F7="",F8=""),"",F7*F8/1000)'
        s["B35"] = round(float(runs.lv_soc1.dropna().iloc[-1]), 1)
        note(s["B35"], LVNOTE)
    s["B34"] = float(runs.iloc[-1].soc1)
    note(s["B34"], f"SOC BMS a riposo alle {runs.iloc[-1].end[:5]} (stima da tensione cella, non coulomb counting).")
    s["F34"] = tick(s["F34"].value, "Sì")
    s["F35"] = f"GitHub FE-02-Data-Analysis – branch main (log pit {date}_*) e can-logs-vehicle (log vettura)"

    # --- Checklist inizio giornata (only measured values; boxes left to the team)
    c = wb["Checklist Inizio Giornata"]
    c["C21"] = f"SOC (%): {r0.soc0:.1f}  (BMS, {r0.start[:5]})"
    c["C22"] = f"ΔV celle (mV): ≈{(r0.vmax0 - r0.vmin0) * 1000:.0f}  ({r0.vmax0:.2f} / {r0.vmin0:.2f} V, BMS 0x677)"
    c["C30"] = f"File: {runs.iloc[0].log} ({'logger vettura' if runs.iloc[0].side == 'vehicle' else 'telemetria pit'})"
    c["C37"] = f"SOC (%): {runs.iloc[-1].soc1:.1f}  (ultimo valore BMS {runs.iloc[-1].end[:5]})"
    if "lv_v0" in runs and runs.lv_v0.notna().any():
        l0 = runs[runs.lv_v0.notna()].iloc[0]
        l1 = runs[runs.lv_v0.notna()].iloc[-1]
        c["C23"] = f"SOC (%): {l0.lv_soc0:.1f}  (BMS LV, stima lineare, {l0.start[:5]})"
        c["C24"] = f"ΔV celle (mV): ≈{l0.lv_spread0:.0f}  (BMS LV; cella 6 la più bassa)"
        c["C38"] = f"SOC (%): {l1.lv_soc1:.1f}  (BMS LV, stima lineare, {l1.end[:5]})"

    # --- Riepilogo
    rp = wb["Riepilogo"]
    for k, r in enumerate(runs.itertuples()):
        row = 4 + k
        rp[f"B{row}"] = r.start[:5]
        if r.dynamic:
            rp[f"D{row}"] = "Libero"
            rp[f"H{row}"] = "OFF"
            rp[f"I{row}"] = "OFF"
        rp[f"K{row}"] = float(r.soc0)
        rp[f"L{row}"] = float(r.soc1)
        rp[f"O{row}"] = float(r.tc_max)
        rp[f"P{row}"] = float(round(r.tm_max, 1))
        bits = [f"{r.vmax:.0f} km/h, {r.ppk:.0f} kW" if r.dynamic else "statico"]
        if r.faults:
            bits.append("FAULT inv. " + ", ".join(t[:5] for t in r.faults))
        if r.vcu_drop:
            bits.append("VCU off CAN2")
        if r.dynamic and r.rlock:
            bits.append(f"{r.rlock} blocc. post.")
        note(rp[f"B{row}"], f"{r.start}–{r.end}, log {r.log} ({r.side})")
        if r.run in gp and gp[r.run]["laps"]:
            L = gp[r.run]["laps"]
            rp[f"S{row}"] = min(x["time_s"] for x in L)
            note(rp[f"S{row}"], f"Miglior giro da GPS GoPro ({gp[r.run]['clip']}), {len(L)} giri completi.")
        rp[f"T{row}"] = "; ".join(bits)
    note(rp["K4"], "SOC BMS (0x666) mediana dei primi / ultimi 3 s del segmento. È una stima da tensione cella: "
                   "sotto carico scende e poi recupera.")

    # --- Run sheets
    for ws, r in run_sheets:
        ws["I2"] = int(r.run)
        ws["I3"] = r.log[11:16].replace("-", ":")
        note(ws["I3"], f"Log: {r.log} ({r.side})")
        ws["B4"] = tick(ws["B4"].value, "Libero")
        ws["B7"] = r.start
        ws["D7"] = r.end
        ws["H7"] = round(r.dist)
        note(ws["H7"], "Distanza da velocità ruote anteriori (non trainate), rapporto 14.5, raggio 0.231 m.")
        if not np.isnan(r.tq):
            ws["G13"] = round(r.tq / 1000 * NM_AT_FULL_LIMIT, 1)
            note(ws["G13"], f"Per motore: max limite di coppia inviato {r.tq:.0f} = {r.tq / 10:.0f} % Mn, "
                            f"100 % = {NM_AT_FULL_LIMIT:.1f} Nm (taratura su massa e accelerazione, REPORT 4.8). "
                            f"Alla ruota: x {GEAR_RATIO}.")
        ws["B14"] = 75
        note(ws["B14"], "STC_POWER_LIMIT_W nel firmware VCU (SimpleTorqueController.h). Valore da codice, non verificato a bordo.")
        ws["B15"] = tick(ws["B15"].value, "OFF")
        ws["G15"] = 0
        ws["B16"] = tick(ws["B16"].value, "OFF")
        ws["G16"] = tick(ws["G16"].value, "OFF")
        ws["B17"] = "No – RWD, stessa coppia INV3 / INV4"
        ws["G17"] = "Lineare, deadband 7 %, saturazione 95 %"
        ws["G18"] = GEAR_RATIO
        ws["B19"] = "Pirelli 185/40-13 Slick"
        ws["G20"] = DRIVER_MASS_KG
        note(ws["G20"], "Peso pilota (team, 15/11/2026); nessuna zavorra nota. Vettura 300,9 kg.")
        ws["B21"] = "VCU FSC_VCU_2026_v1 (RWD)"
        ws["G21"] = r.log
        ws["B24"], ws["C24"] = float(r.soc0), float(r.soc1)
        ws["B25"], ws["C25"] = float(r.v0), float(r.v1)
        ws["B26"], ws["C26"] = round(float(r.vmin0), 3), round(float(r.vmin1), 3)
        note(ws["C26"], f"A riposo. Minimo sotto carico durante il run: {r.vmin_run:.2f} V.")
        ws["B27"], ws["C27"] = float(r.tc0), float(r.tc1)
        if getattr(r, "lv_v0", None) is not None and not pd.isna(r.lv_v0):
            ws["B28"], ws["C28"] = round(float(r.lv_soc0), 1), round(float(r.lv_soc1), 1)
            note(ws["B28"], "BMS LV: SOC lineare sulla tensione media di cella (3,0-4,2 V), non coulomb counting.")
            ws["B29"], ws["C29"] = round(float(r.lv_v0), 2), round(float(r.lv_v1), 2)
            ws["B30"], ws["C30"] = round(float(r.lv_cmin0), 3), round(float(r.lv_cmin1), 3)
            note(ws["B30"], "Cella 6 è sempre la più bassa (≈190 mV sotto la cella 1); bilanciamento mai attivo nel log.")
            if not pd.isna(r.lv_t0):
                ws["B31"], ws["C31"] = round(float(r.lv_t0), 1), round(float(r.lv_t1), 1)
                note(ws["B31"], "Max dei sensori 1-24 del BMS LV (25-32 non collegati).")
            ws["G49"] = round(float(r.lv_wh) / 1000, 4)
            note(ws["G49"], "∫ V·I dt dal BMS LV durante il run (corrente con risoluzione 0,156 A; a vuoto legge 0,78 A).")
        if r.tm0 is not None:
            ws["G24"] = round(float(r.tm0), 1)
        ws["H24"] = round(float(r.tm1), 1)
        note(ws["H24"], f"Fine run. Massimo durante il run: {r.tm_max:.1f} °C.")
        ws["G25"] = ws["G25"].value + f"   → INV{r.hot} (nodo {6 if r.hot == 4 else 5}, post.)"
        if r.tinv0 is not None:
            ws["G26"] = round(float(r.tinv0), 1)
        ws["H26"] = round(float(r.tinv1), 1)
        brakes = []
        if r.rlock or r.flock:
            brakes.append(f"Bloccaggi in frenata dai log: {r.rlock} posteriori, {r.flock} anteriori "
                          "(ruota < 15 % della più veloce per ≥ 50 ms).")
        if r.rlock > 2 * max(r.flock, 1):
            brakes.append("Posteriori bloccano per primi -> verificare brake bias.")
        if brake_line is not None:
            w = brake_line[(brake_line.t >= r.t0) & (brake_line.t <= r.t1 + 300)]   # + 5 min of heat soak
            wr = w[w.t <= r.t1]
            if len(wr):
                brakes.append(f"Temperatura linea freno post. DX (PicoLog ch7): {wr['bl'].iloc[0]:.1f} -> "
                              f"{wr['bl'].iloc[-1]:.1f} °C nel run, max {w['bl'].max():.1f} °C "
                              f"entro 5 min dalla fine.")
        ws["E40"] = " ".join(brakes) if brakes else "Nessun bloccaggio rilevato dai log."
        ws["B46"] = round(float(r.vmax), 1)
        note(ws["B46"], "Velocità ruote anteriori non trainate (motori INV1/INV2), rapporto 14.5, raggio 0.231 m."
             + (f" GPS GoPro: {gp[r.run]['vmax']:.1f} km/h." if r.run in gp else ""))
        if r.run in gp:
            G = gp[r.run]
            ws["G21"] = f"{r.log} / GoPro {G['clip']}"
            note(ws["G21"], f"Video GoPro {G['clip']} ({G['t_from']}–{G['t_to']}, copre {G['cover'] * 100:.0f} % del run); "
                            f"orologio logger = ora GPS {G['offset']:+.2f} s, scarto velocità {G['rms']:.2f} m/s.")
            note(ws["H7"], "Distanza da velocità ruote anteriori (non trainate), rapporto 14.5, raggio 0.231 m. "
                           f"GPS GoPro: {G['dist']:.0f} m sulla parte coperta dal video.")
            L = G["laps"]
            ws["F7"] = len(L)
            note(ws["F7"], "Giri completi dalla GPS GoPro: tra due passaggi verso nord sulla linea del rettilineo "
                           "principale. Giro di uscita e di rientro esclusi.")
            if L:
                times = [x["time_s"] for x in L]
                best = min(L, key=lambda x: x["time_s"])
                ws["B45"] = round(best["time_s"], 2)
                note(ws["B45"], f"Miglior giro: n° {best['n']} ({best['time_s']:.2f} s, v max {best['vmax']:.0f} km/h). "
                                "Tutti i giri (s): " + ", ".join(f"{x:.2f}" for x in times) + ". Fonte: GPS GoPro.")
                ws["G45"] = round(float(np.mean(times)), 2)
                note(ws["G45"], f"Media di {len(times)} giri completi (GPS GoPro).")
        ws["G46"] = float(r.ipk)
        ws["B47"] = round(float(r.ppk), 1)
        if not np.isnan(r.tq):
            wt = wheel_torque.get(int(r.run))
            if wt is not None:
                ws["G47"] = round(wt, 0)
                note(ws["G47"], "Coppia massima ALLA RUOTA (posteriore più carica), dalla corrente di coppia AMK a 100 Hz "
                                "x rapporto 14,5 (scripts/wheel_torque.py). Incertezza ≈ ±7 %. Anteriori: 0 Nm (non trainate).")
        ws["G48"] = 0
        ws["B49"] = round(r.e_kwh, 3)
        note(ws["B49"], "Calcolata da BMS (0x666) ∫V·I dt, non da inverter/EM (energy meter 0x430 non presente sul bus). "
                        "Include l'offset di ~1.3 A del sensore corrente a vuoto.")
        ws["B53"] = anomalies(r)
        ws["B55"] = "Compilato automaticamente dai log CAN – da verificare"
    return wb


# ----------------------------------------------------------------------------- drawings
def track_png(date: str, out: Path) -> bool:
    """Track map of the day from the GoPro GPS (all clips of that day), with the start/finish line,
    driving direction, rear lock-ups and, on 14/11, the rear-left gearbox seizure."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    clips = gopro.load_clips(ROOT / "data" / "gopro", ROOT / "gopro")
    day0 = pd.Timestamp(date, tz="Europe/Rome").timestamp()
    gps = [c["gps"] for c in clips if len(c["gps"]) and day0 <= c["gps"].t.iloc[0] < day0 + 86400]
    if not gps:
        return False
    g = pd.concat(gps)
    g = g[g.v_ms > 1]
    x, y = gopro.track_xy(g.lat, g.lon)
    INK, INK2, GRID, BG = "#0b0b0b", "#52514e", "#c9c8c3", "#ffffff"
    from matplotlib.colors import LinearSegmentedColormap
    vmax = float(g.v_ms.max() * 3.6)
    cmap = LinearSegmentedColormap.from_list("v", ["#cde2fb", "#2a78d6", "#0d366b"])
    fig, ax = plt.subplots(figsize=(7.5, 9), facecolor=BG)
    sc = ax.scatter(x, y, c=g.v_ms * 3.6, s=1.2, cmap=cmap, vmin=0, vmax=vmax, zorder=2)
    cb = fig.colorbar(sc, ax=ax, fraction=0.03, pad=0.01, shrink=0.5, location="right")
    cb.set_label("velocità GPS (km/h)", color=INK2)
    cb.outline.set_visible(False)
    xl0, xl1 = x.min() - 60, x.max() + 60
    ax.set_xlim(xl0, xl1)
    ax.plot([x.min() - 8, x.max() + 8], [gopro.GATE_Y_M] * 2, color=INK, lw=1.2, ls="--", zorder=3)
    ax.text(x.min() - 10, gopro.GATE_Y_M, "linea del giro\n(passaggio verso nord)", va="center", ha="right", fontsize=8, color=INK)
    # direction arrows on the main straight
    ax.annotate("", xy=(x.min() - 4, 15), xytext=(x.min() - 4, -15), arrowprops=dict(arrowstyle="-|>", color=INK2, lw=1.2))
    ax.text(x.min() - 6, 0, "senso di marcia", rotation=90, va="center", ha="right", fontsize=8, color=INK2)
    lk = ROOT / "reports"
    n_lock = 0
    for f in sorted(lk.glob(f"lockups_{date}_run*_gps.csv")):
        e = pd.read_csv(f)
        e = e[e.event == "lock"] if "event" in e else e
        for w, col in ((3, "#2a78d6"), (4, "#eb6834")):
            d = e[e.wheel == w]
            ax.scatter(d.x, d.y, s=28, color=col, edgecolor=BG, linewidth=1, zorder=4,
                       label=("bloccaggio post. SX" if w == 3 else "bloccaggio post. DX") if n_lock == 0 else None)
        n_lock += 1
    if date == "2026-11-14":
        tm = pd.Timestamp("2026-11-14 12:33:57.25", tz="Europe/Rome").timestamp()
        c = [c for c in clips if c["clip"] == "GH010120"]
        if c:
            gg = c[0]["gps"]
            tt = gg.t + -1.44
            xs, ys = gopro.track_xy(np.interp(tm, tt, gg.lat), np.interp(tm, tt, gg.lon))
            ax.scatter([xs], [ys], marker="X", s=140, color=INK, edgecolor=BG, linewidth=1.2, zorder=5,
                       label="blocco riduttore post. SX (12:33:57)")
    ax.plot([xl0 + 5, xl0 + 25], [y.min()] * 2, color=INK2, lw=1.5)
    ax.text(xl0 + 5, y.min() + 2, "20 m", fontsize=8, color=INK2)
    ax.set_aspect("equal")
    ax.set_xticks([]); ax.set_yticks([])
    for sp in ax.spines.values():
        sp.set_visible(False)
    fig.suptitle(f"Tracciato {'/'.join(reversed(date.split('-')))} – GPS GoPro (nord in alto)", x=0.03, ha="left",
                 fontsize=11, fontweight="bold")
    if ax.get_legend_handles_labels()[0]:
        ax.legend(loc="upper left", frameon=False, fontsize=8)
    fig.tight_layout()
    fig.savefig(out, dpi=110, facecolor=BG)
    plt.close(fig)
    return True


def reinject_drawings(template: Path, tmp: Path, out: Path, run_titles: list[str], track: Path | None = None):
    src = zipfile.ZipFile(template)
    dst_in = zipfile.ZipFile(tmp)
    files = {n: dst_in.read(n) for n in dst_in.namelist()}

    def sheet_paths(names):
        wbx = files["xl/workbook.xml"].decode()
        rels = files["xl/_rels/workbook.xml.rels"].decode()
        rid2t = dict(re.findall(r'<Relationship[^>]*Id="([^"]+)"[^>]*Target="([^"]+)"', rels))
        rid2t.update({a: b for b, a in re.findall(r'<Relationship[^>]*Target="([^"]+)"[^>]*Id="([^"]+)"', rels)})
        out = {}
        for name, rid in re.findall(r'<sheet [^>]*name="([^"]+)"[^>]*r:id="([^"]+)"', wbx):
            t = rid2t[rid].lstrip("/")
            out[name] = t if t.startswith("xl/") else "xl/" + t
        return out

    paths = sheet_paths(None)
    # original: sheet name -> drawing file
    orig_map = {"Sessione": "drawing1.xml", "Checklist Inizio Giornata": "drawing2.xml",
                "Checklist Pre-Run": "drawing3.xml", "Scheda Run": "drawing4.xml", "Riepilogo": "drawing5.xml"}
    jobs = [(name, d, f"fe_{d}") for name, d in orig_map.items()]
    for k, t in enumerate(run_titles):
        jobs.append((t, "drawing4.xml", f"fe_run{k + 1}.xml"))
    files["xl/media/fe_logo.png"] = src.read("xl/media/image1.png")
    ct = files["[Content_Types].xml"].decode()
    if 'Extension="png"' not in ct:
        ct = ct.replace("<Default ", '<Default Extension="png" ContentType="image/png"/><Default ', 1)
    for sheet_name, orig_d, new_d in jobs:
        files[f"xl/drawings/{new_d}"] = src.read(f"xl/drawings/{orig_d}")
        drels = src.read(f"xl/drawings/_rels/{orig_d}.rels").decode().replace("../media/image1.png", "../media/fe_logo.png")
        files[f"xl/drawings/_rels/{new_d}.rels"] = drels.encode()
        ct = ct.replace("</Types>", f'<Override PartName="/xl/drawings/{new_d}" '
                        'ContentType="application/vnd.openxmlformats-officedocument.drawing+xml"/></Types>')
        sp = paths[sheet_name]
        relp = sp.replace("worksheets/", "worksheets/_rels/") + ".rels"
        rid = "rIdFeDrw"
        rel = (f'<Relationship Id="{rid}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/drawing" '
               f'Target="../drawings/{new_d}"/>')
        if relp in files:
            files[relp] = files[relp].decode().replace("</Relationships>", rel + "</Relationships>").encode()
        else:
            files[relp] = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<Relationships '
                           'xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                           + rel + "</Relationships>").encode()
        x = files[sp].decode()
        if 'xmlns:r="' not in x[:600]:
            x = x.replace("<worksheet ", '<worksheet xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" ', 1)
        tag = f'<drawing r:id="{rid}"/>'
        m = re.search(r"<legacyDrawing|<legacyDrawingHF|<picture|<oleObjects|<controls|<webPublishItems|<tableParts|<extLst|</worksheet>", x)
        x = x[:m.start()] + tag + x[m.start():]
        files[sp] = x.encode()
    if track is not None and "Tracciato Pista" in paths:
        from PIL import Image
        wpx, hpx = Image.open(track).size
        files["xl/media/fe_track.png"] = track.read_bytes()
        files["xl/drawings/fe_track.xml"] = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
            '<xdr:wsDr xmlns:xdr="http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing" '
            'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            '<xdr:oneCellAnchor><xdr:from><xdr:col>0</xdr:col><xdr:colOff>0</xdr:colOff><xdr:row>1</xdr:row><xdr:rowOff>0</xdr:rowOff></xdr:from>'
            f'<xdr:ext cx="{wpx * 9525}" cy="{hpx * 9525}"/>'
            '<xdr:pic><xdr:nvPicPr><xdr:cNvPr id="2" name="Tracciato GPS"/><xdr:cNvPicPr><a:picLocks noChangeAspect="1"/></xdr:cNvPicPr></xdr:nvPicPr>'
            '<xdr:blipFill><a:blip r:embed="rIdTrk"/><a:stretch><a:fillRect/></a:stretch></xdr:blipFill>'
            f'<xdr:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="{wpx * 9525}" cy="{hpx * 9525}"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></xdr:spPr>'
            '</xdr:pic><xdr:clientData/></xdr:oneCellAnchor></xdr:wsDr>').encode()
        files["xl/drawings/_rels/fe_track.xml.rels"] = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rIdTrk" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="../media/fe_track.png"/>'
            '</Relationships>').encode()
        ct = ct.replace("</Types>", '<Override PartName="/xl/drawings/fe_track.xml" '
                        'ContentType="application/vnd.openxmlformats-officedocument.drawing+xml"/></Types>')
        sp = paths["Tracciato Pista"]
        relp = sp.replace("worksheets/", "worksheets/_rels/") + ".rels"
        rel = ('<Relationship Id="rIdFeTrk" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/drawing" '
               'Target="../drawings/fe_track.xml"/>')
        if relp in files:
            files[relp] = files[relp].decode().replace("</Relationships>", rel + "</Relationships>").encode()
        else:
            files[relp] = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<Relationships '
                           'xmlns="http://schemas.openxmlformats.org/package/2006/relationships">' + rel + "</Relationships>").encode()
        x = files[sp].decode()
        if 'xmlns:r="' not in x[:600]:
            x = x.replace("<worksheet ", '<worksheet xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" ', 1)
        m = re.search(r"<legacyDrawing|<legacyDrawingHF|<picture|<oleObjects|<controls|<webPublishItems|<tableParts|<extLst|</worksheet>", x)
        x = x[:m.start()] + '<drawing r:id="rIdFeTrk"/>' + x[m.start():]
        files[sp] = x.encode()
    files["[Content_Types].xml"] = ct.encode()
    # make Excel recalculate formulas on open
    w = files["xl/workbook.xml"].decode()
    if "<calcPr" in w:
        w = re.sub(r"<calcPr([^>]*)/>", lambda m: "<calcPr" + re.sub(r'\s*fullCalcOnLoad="[^"]*"', "", m.group(1)) + ' fullCalcOnLoad="1"/>', w)
    files["xl/workbook.xml"] = w.encode()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for n in ["[Content_Types].xml"] + [n for n in files if n != "[Content_Types].xml"]:
            z.writestr(n, files[n])


def main():
    import argparse
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("template", type=Path, help="empty FE_02_Test_sheets_v2.xlsx")
    ap.add_argument("output", type=Path)
    ap.add_argument("--date", default="2026-11-08", help="test day, YYYY-MM-DD (default: %(default)s)")
    a = ap.parse_args()
    runs = build_runs(a.date)
    wb = fill(a.template, a.output, runs, a.date)
    tmp = a.output.with_suffix(".tmp.xlsx")
    wb.save(tmp)
    trk = a.output.with_suffix(".track.png")
    has_trk = track_png(a.date, trk)
    reinject_drawings(a.template, tmp, a.output, [f"Run {r}" for r in runs[runs.dynamic].run], trk if has_trk else None)
    if has_trk:
        trk.unlink()
    tmp.unlink()
    print(runs[["run", "start", "end", "dynamic", "soc0", "soc1", "vmax", "ipk", "ppk", "pulls", "rlock", "faults"]].to_string())
    print("wrote", a.output)


if __name__ == "__main__":
    main()
