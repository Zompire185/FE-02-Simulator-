"""FE-02 vehicle parameters and signals derived from them.

Sources
  GEAR_RATIO        14.5 - team (motor : wheel)
  TYRE_D_FREE_M     0.4746 m - tyre datasheet, 185/40-13 slick, diameter @ 2 bar
  R_ROLL_M          0.231 m - effective rolling radius fitted on 08/11/2026 data:
                    undriven front motor speed vs GPS speed (GPS truncation corrected,
                    1.8 s GPS lag, speeds >= 7 m/s) -> 0.230 .. 0.233 m, i.e. ~2.5 %
                    below the free radius, as expected for a loaded tyre.
Drive layout: RWD (INV3/INV4 rear driven, INV1/INV2 front undriven -> speed reference).
"""
from __future__ import annotations

import numpy as np
import pandas as pd

GEAR_RATIO = 14.5
TYRE_D_FREE_M = 0.4746
R_FREE_M = TYRE_D_FREE_M / 2
R_ROLL_M = 0.231
DRIVEN = (3, 4)      # rear: INV3 = rear LEFT, INV4 = rear RIGHT (from the 14/11 rear-left gearbox
                     # seizure: INV3's wheel locked, REPORT 4.9). Front left/right not known.
UNDRIVEN = (1, 2)    # front

RPM_TO_MS = 2 * np.pi / 60 / GEAR_RATIO * R_ROLL_M   # motor rpm -> m/s at the tyre

# Vehicle mass (team, 15/11/2026): car 300.9 kg + driver 79.4 kg.
CAR_MASS_KG = 300.9
DRIVER_MASS_KG = 79.4
VEHICLE_MASS_KG = CAR_MASS_KG + DRIVER_MASS_KG          # 380.3 kg
ROTATING_MASS_FACTOR = 1.04                              # wheels/motors/gears, estimate

# Motor torque from the AMK torque current (Actual Values 1, raw Iq counts).
# 1) Shape: while torque-limited, Iq_raw = 6.26 x torque limit (0.1 % Mn) on both inverters,
#    linear from 16 % to 100 % Mn -> 100 % of the limit = 6260 counts (08/11 + 14/11).
# 2) Scale: with the vehicle mass and the drag measured by coasting on 14/11 (~300 N at
#    10-40 km/h), k = (m_eff*a + drag) / F(Mn = 9.8 Nm) = 1.11 (IQR 1.04-1.19; 1.08-1.14 for
#    m_eff = 1.00-1.08 m). So 100 % of the limit = 9.8 x 1.11 = 10.9 Nm per motor, +-7 %.
#    REPORT 4.8; scripts/wheel_torque.py --calibrate repeats the fit.
MOTOR_MN_NM = 9.8                       # AMK nominal torque (the unit of the torque limit)
IQ_RAW_AT_MN = 6260.0
TORQUE_SCALE = 1.11                     # from vehicle dynamics, see above
NM_PER_IQ_RAW = MOTOR_MN_NM * TORQUE_SCALE / IQ_RAW_AT_MN
NM_AT_FULL_LIMIT = MOTOR_MN_NM * TORQUE_SCALE          # 10.9 Nm per motor at 100 % of the limit
GEARBOX_EFF = 1.0          # not applied (unknown); wheel torque = motor torque x gear ratio


def add_vehicle_signals(ts: pd.DataFrame, smooth_s: float = 0.3) -> pd.DataFrame:
    """Add wheel speeds, vehicle speed (front, undriven), rear slip, longitudinal
    acceleration and distance to a 10 Hz time series from ``to_timeseries``."""
    ts = ts.copy()
    for i in (1, 2, 3, 4):
        c = f"inv{i}_speed_rpm"
        if c in ts:
            ts[f"wheel{i}_speed_kmh"] = ts[c].abs() * RPM_TO_MS * 3.6
    if not all(f"wheel{i}_speed_kmh" in ts for i in (1, 2, 3, 4)):
        return ts
    v_front = ts[[f"wheel{i}_speed_kmh" for i in UNDRIVEN]].mean(axis=1)
    v_rear = ts[[f"wheel{i}_speed_kmh" for i in DRIVEN]].mean(axis=1)
    ts["veh_speed_kmh"] = v_front
    ts["rear_slip"] = (v_rear - v_front) / v_front.clip(lower=5.0)
    dt = float(np.median(np.diff(ts.t))) if len(ts) > 1 else 0.1
    n = max(1, int(round(smooth_s / dt)))
    v_ms = (v_front / 3.6).rolling(n, center=True, min_periods=1).mean()
    ts["veh_ax_g"] = np.gradient(v_ms.to_numpy(), dt) / 9.81
    # torque: motor shaft and wheel (rear driven wheels; fronts deliver no drive torque)
    for i in (1, 2, 3, 4):
        if f"inv{i}_iq_raw" in ts:
            ts[f"inv{i}_torque_Nm"] = ts[f"inv{i}_iq_raw"] * NM_PER_IQ_RAW
            ts[f"wheel{i}_torque_Nm"] = ts[f"inv{i}_torque_Nm"] * GEAR_RATIO * GEARBOX_EFF
    if "wheel3_torque_Nm" in ts and "wheel4_torque_Nm" in ts:
        ts["rear_axle_torque_Nm"] = ts.wheel3_torque_Nm + ts.wheel4_torque_Nm
        ts["tractive_force_N"] = ts.rear_axle_torque_Nm / R_ROLL_M
    run = ts["run"] if "run" in ts else pd.Series(0, index=ts.index)
    ts.loc[run < 0, ["veh_speed_kmh", "rear_slip", "veh_ax_g"]] = np.nan
    ts["veh_distance_m"] = (v_front.fillna(0) / 3.6 * dt).where(run >= 0, 0).cumsum()
    return ts
