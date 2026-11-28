"""FE-02 CAN message definitions, derived from the firmware on the ``firmware`` branch.

Every decoder takes the frames of a single CAN ID (columns ``t, b0..b7``) and
returns a DataFrame with ``t`` plus physical signals.  The *source of truth*
for each encoding is the **transmitting** firmware; where the receiving
firmware decodes differently this is noted (see ``docs/CAN_MATRIX.md``).

Firmware references (paths inside the firmware branch zips):
  VCU  : FSC-Vehicle-Control-Unit-Code-main/FSC_VCU_2026_v1/src/first_run.cpp
  AMK  : .../FSC_VCU_2026_v1/lib/AMK_Control_Lib/AMK_Address.h, AMK_Fixed_Control.cpp
  BMS  : BMS-HV-2026-FINALE--main/main/main.ino, adBms_Application.cpp
  PDU  : PDU-main/pdu5.ino
  Dash : dashboard-V3-main/CANmessage.h, CAN.cpp   (also defines the 0x430 energy meter)
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

import numpy as np
import pandas as pd


# ----------------------------------------------------------------------------- helpers
def _b(df, i) -> np.ndarray:
    return df[f"b{i}"].to_numpy().astype(np.uint16)


def _u16le(df, lo) -> np.ndarray:  # little endian unsigned
    return _b(df, lo) | (_b(df, lo + 1) << 8)


def _i16le(df, lo) -> np.ndarray:
    return _u16le(df, lo).astype(np.int16).astype(np.int32)


def _u16be(df, hi) -> np.ndarray:  # big endian unsigned (MSB first)
    return (_b(df, hi) << 8) | _b(df, hi + 1)


def _bits(out: dict, byte, names: dict[int, str]):
    byte = np.asarray(byte).astype(np.uint16)
    for bit, name in names.items():
        out[name] = ((byte >> bit) & 1).astype(np.uint8)


# ----------------------------------------------------------------------------- AMK inverters
# AMK_Address.h: node addresses 1, 2, 5, 6 ; AV1 = 0x282+node, AV2 = 0x284+node, SP = 0x183+node
# INV1/INV2 are driven by the FWD branch (front), INV3/INV4 by RWD (rear).
# safety_lib.h currently has "#define RWD" -> only 0x188 / 0x189 setpoints are sent.
AMK_NODES = {1: 0x01, 2: 0x02, 3: 0x05, 4: 0x06}
AMK_POSITION = {1: "front", 2: "front", 3: "rear", 4: "rear"}

AMK_STATUS_BITS = {8: "SystemReady", 9: "Error", 10: "Warn", 11: "QuitDcOn",
                   12: "DcOn", 13: "QuitInverterOn", 14: "InverterOn", 15: "Derating"}
AMK_CONTROL_BITS = {8: "InverterOn", 9: "DcOn", 10: "Enable", 11: "ErrorReset"}

# AMK DD5 / A2370DD racing-kit nominal scaling. TorqueCurrent / MagnetizingCurrent are
# transmitted in device units: I[A] = raw * 107.2 / 16384 (AMK PDK). Verify in AIPEX.
AMK_CURRENT_SCALE_A = 107.2 / 16384
# Torque limits in AMK units are 0.1 % of nominal torque Mn (Mn = 9.8 Nm for the A2370DD).
# NOTE: SimpleTorqueController.h assumes 1 LSB = 0.01 Nm (STC_TORQUE_TO_LSB = 100).
AMK_MN_NM = 9.8


def dec_amk_av1(df, inv):
    out = {"t": df.t.to_numpy()}
    status = _u16le(df, 0)
    out[f"inv{inv}_status"] = status
    _bits(out, status >> 8, {k - 8: f"inv{inv}_{v}" for k, v in AMK_STATUS_BITS.items()})
    out[f"inv{inv}_speed_rpm"] = _i16le(df, 2)
    out[f"inv{inv}_iq_raw"] = _i16le(df, 4)
    out[f"inv{inv}_id_raw"] = _i16le(df, 6)
    out[f"inv{inv}_iq_A"] = out[f"inv{inv}_iq_raw"] * AMK_CURRENT_SCALE_A
    return pd.DataFrame(out)


def dec_amk_av2(df, inv):
    return pd.DataFrame({
        "t": df.t.to_numpy(),
        f"inv{inv}_T_motor_C": _i16le(df, 0) * 0.1,
        f"inv{inv}_T_inverter_C": _i16le(df, 2) * 0.1,
        f"inv{inv}_error_info": _u16le(df, 4),
        f"inv{inv}_T_igbt_C": _i16le(df, 6) * 0.1,
    })


def dec_amk_sp(df, inv):
    out = {"t": df.t.to_numpy()}
    ctrl = _u16le(df, 0)
    out[f"inv{inv}_sp_control"] = ctrl
    _bits(out, ctrl >> 8, {k - 8: f"inv{inv}_sp_{v}" for k, v in AMK_CONTROL_BITS.items()})
    out[f"inv{inv}_sp_speed_rpm"] = _i16le(df, 2)
    out[f"inv{inv}_sp_torque_pos_raw"] = _i16le(df, 4)
    out[f"inv{inv}_sp_torque_neg_raw"] = _i16le(df, 6)
    # interpretation used by the VCU code (0.01 Nm / LSB)
    out[f"inv{inv}_sp_torque_pos_Nm"] = out[f"inv{inv}_sp_torque_pos_raw"] * 0.01
    return pd.DataFrame(out)


# ----------------------------------------------------------------------------- VCU -> dashboard 0x2FE
VCU_STATUS_LOW = {0: "vcu_err_apps", 1: "vcu_err_imu", 2: "vcu_err_inv", 3: "vcu_err_gps",
                  4: "vcu_no_regen", 5: "vcu_err_steer", 6: "vcu_err_tv", 7: "vcu_fault"}


def dec_vcu_display(df):
    """Byte 0 is (uint8)TV_FSC.getSpeedEst(): vehicle speed in **m/s** (team, 16/11/2026 - NOT km/h),
    truncated to whole m/s (1 m/s = 3.6 km/h steps), although the dashboard labels it km/h.
    Decoded as vcu_gps_speed_ms, with vcu_gps_speed_kmh = x 3.6. Bytes 1/2/4/5 are value*100 clamped to 0..99 - the brake
    byte is the raw ADC*100 so it is always 99 (not usable). Byte 6 is built with a buggy
    loop (statusLow >> i) and byte 7 is hard-coded 0."""
    out = {
        "t": df.t.to_numpy(),
        "vcu_gps_speed_ms": df.b0.to_numpy(),
        "vcu_gps_speed_kmh": df.b0.to_numpy() * 3.6,
        "vcu_motor_map_pct": df.b1.to_numpy(),
        "vcu_regen_pct": df.b2.to_numpy(),
        "vcu_jolly": df.b3.to_numpy(),
        "vcu_apps_pct": df.b4.to_numpy(),
        "vcu_brake_pct": df.b5.to_numpy(),
        "vcu_status_low": df.b6.to_numpy(),
        "vcu_status_high": df.b7.to_numpy(),
    }
    _bits(out, df.b6, VCU_STATUS_LOW)
    return pd.DataFrame(out)


# ----------------------------------------------------------------------------- BMS
BMS_STATUS_BITS = {0: "bms_overvolt", 1: "bms_undervolt", 2: "bms_overtemp", 3: "bms_undertemp",
                   4: "bms_isospi_err", 5: "bms_sdc_open", 6: "bms_temp_warn", 7: "bms_sdc_sense"}
CELL_LSB = 0.007422


def _bms_cell_from_wrapped(b):
    """0x666 bytes 4/5 are sent as (uint8)(V/0.007422 - 2.4) - the offset is applied in the
    wrong domain so the value overflows and wraps mod 256.  Unwrap it:
    V = (b + 2.4 + 256*k) * 0.007422 with k chosen so that V is a plausible cell voltage:
      b <= 64 -> k = 2 (3.82 .. 4.30 V) ;  b >= 79 -> k = 1 (2.50 .. 3.81 V) ; otherwise NaN.
    """
    b = b.to_numpy().astype(float)
    k = np.where(b <= 64, 2, np.where(b >= 79, 1, np.nan))
    return (b + 2.4 + 256 * k) * CELL_LSB


def dec_bms_fast(df):
    """0x666 BMS -> VCU, 10 Hz (canSend_BMS_Fast)."""
    out = {"t": df.t.to_numpy(), "bms_status": df.b0.to_numpy()}
    _bits(out, df.b0, BMS_STATUS_BITS)
    out["bms_V_pack"] = df.b1.to_numpy() + 350.0
    out["bms_I_A"] = (_u16be(df, 2).astype(float) - 32768) * 0.05
    out["bms_V_cell_max"] = _bms_cell_from_wrapped(df.b4)
    out["bms_V_cell_min"] = _bms_cell_from_wrapped(df.b5)
    out["bms_SOC_pct"] = df.b6.to_numpy() * 0.5
    out["bms_T_max_C"] = df.b7.to_numpy() * 0.25 + 6.25
    return pd.DataFrame(out)


def dec_bms_slow(df):
    """0x677 BMS -> dashboard, 1 Hz (canSend_BMS_Slow). Current is plain int16 (no offset)."""
    out = {"t": df.t.to_numpy(), "bms_status": df.b0.to_numpy()}
    _bits(out, df.b0, BMS_STATUS_BITS)
    out["bms_V_pack"] = df.b1.to_numpy() + 350.0
    out["bms_I_A"] = _u16be(df, 2).astype(np.int16) * 0.05
    out["bms_V_cell_max"] = df.b4.to_numpy() * CELL_LSB + 2.4
    out["bms_V_cell_min"] = df.b5.to_numpy() * CELL_LSB + 2.4
    out["bms_SOC_pct"] = df.b6.to_numpy() * 0.5
    out["bms_T_max_C"] = df.b7.to_numpy() * 0.25 + 6.25
    return pd.DataFrame(out)


def dec_bms_fault(df):
    out = {"t": df.t.to_numpy(), "bms_fault_status": df.b0.to_numpy()}
    _bits(out, df.b0, {k: v + "_fault" for k, v in BMS_STATUS_BITS.items()})
    return pd.DataFrame(out)


# ----------------------------------------------------------------------------- PDU 0x777
def dec_pdu(df):
    """0x777 PDU, 100 ms. Layout of the fixed firmware (PDU5 pdu5.ino, 15/11/2026: codificaCAN()
    = round((value - offset) / resolution), 0..255): T water 0.5 degC/bit, flow 0.1 L/min/bit,
    V_LV = 10 + 0.1 V/bit, PWM 0-255, status bits 0-5. A temperature/flow byte of 0 = sensor not
    valid (open/short, or a temperature below 15 degC). The old pdu5.ino multiplied instead of
    dividing; 0x777 was only ever seen in simulated telemetry, so no real log uses that layout."""
    b7 = df.b7.to_numpy()
    inval = lambda x: np.where(x == 0, np.nan, x)  # noqa: E731
    return pd.DataFrame({
        "t": df.t.to_numpy(),
        "pdu_T_water1_C": inval(df.b0.to_numpy()) * 0.5,
        "pdu_T_water2_C": inval(df.b1.to_numpy()) * 0.5,
        "pdu_flow1_lpm": inval(df.b2.to_numpy()) * 0.1,
        "pdu_flow2_lpm": inval(df.b3.to_numpy()) * 0.1,
        "pdu_V_lv": df.b4.to_numpy() * 0.1 + 10.0,
        "pdu_pwm_fans": df.b5.to_numpy(),
        "pdu_pwm_pumps": df.b6.to_numpy(),
        "pdu_status": b7,
        "pdu_lv_overvolt": b7 & 1,
        "pdu_lv_undervolt": (b7 >> 1) & 1,
        "pdu_cool_overtemp": (b7 >> 2) & 1,
        "pdu_low_flow": (b7 >> 3) & 1,
        "pdu_sensor_fault": (b7 >> 4) & 1,
        "pdu_hv_cable_overtemp": (b7 >> 5) & 1,
    })


# ----------------------------------------------------------------------------- Energy meter 0x430
EM_STATUS = {0x00: "NONE", 0x01: "IDLE", 0x03: "LOGGING", 0x08: "FAULT"}


def dec_energy_meter(df):
    """0x430 (FS energy meter, decoding from dashboard CANmessage.h). Little-endian int16."""
    v = _i16le(df, 4) * 0.04
    i = _i16le(df, 6) * 0.05
    return pd.DataFrame({
        "t": df.t.to_numpy(),
        "em_msg_cnt": df.b0.to_numpy(),
        "em_status": df.b1.to_numpy(),
        "em_P_W": _i16le(df, 2) * 3.0,
        "em_V": v,
        "em_I_A": i,
    })


# ----------------------------------------------------------------------------- IMU / GPS / steering (VCU CAN logger)
# Source: VCU firmware that ran on 14/11/2026, FerraraSquadraCorse/FSC-Vehicle-Control-Unit-Code branch
# DynamicTestsNOAPPS_IMU_log (72269e9), first_run.cpp SendCanLoggerData(), CAN2, every 100 ms.
# NOTE: the IDs differ from "CAN Log Decode.pdf": in the code 0x674 = Euler (+ steering) and 0x678 = gyro.
# NOTE: none of these frames was ever transmitted on 08/11 or 14/11: initCan2() calls setMaxMB(2), so
# mailboxes mb2..mb4 used by SendCanLoggerData are out of range and sendMessage() returns MB_ERR_INVALID_MB.
# All fields int16/uint16 little endian.
def dec_imu_accel(df):
    """0x670: accel x/y/z in milli-g (int16), GPS speed in 0.01 m/s (uint16, bytes 6-7)."""
    return pd.DataFrame({
        "t": df.t.to_numpy(),
        "imu_ax_g": _i16le(df, 0) / 1000,
        "imu_ay_g": _i16le(df, 2) / 1000,
        "imu_az_g": _i16le(df, 4) / 1000,
        "gps_speed_ms": _u16le(df, 6) / 100,
    })


def dec_imu_gyro(df):
    """0x678: gyro x/y/z in 0.1 deg/s (int16)."""
    return pd.DataFrame({
        "t": df.t.to_numpy(),
        "imu_gx_dps": _i16le(df, 0) / 10,
        "imu_gy_dps": _i16le(df, 2) / 10,
        "imu_gz_dps": _i16le(df, 4) / 10,
    })


def dec_imu_euler(df):
    """0x674: roll/pitch/yaw in 0.01 deg (int16); byte 6 = steering sensor, ADC/4096 in % (0-100)."""
    return pd.DataFrame({
        "t": df.t.to_numpy(),
        "imu_roll_deg": _i16le(df, 0) / 100,
        "imu_pitch_deg": _i16le(df, 2) / 100,
        "imu_yaw_deg": _i16le(df, 4) / 100,
        "steering_pct": df.b6.to_numpy().astype(float),
    })


# ----------------------------------------------------------------------------- charger control 0x1806E5F4
def dec_charger_ctrl(df):
    """0x1806E5F4 (29-bit) charge controller -> charger, TC/Elcon charger protocol, as used by
    the BMS (main.ino canRead: byte 4 bit 0 = stop -> stop balancing) and the dashboard
    (CTRLtoCH: 0.1 V / 0.1 A, enable with inverted logic). Big endian set-points."""
    return pd.DataFrame({
        "t": df.t.to_numpy(),
        "chg_V_set": _u16be(df, 0) * 0.1,
        "chg_I_set": _u16be(df, 2) * 0.1,
        "chg_stop": (df.b4.to_numpy() & 1).astype(np.uint8),
    })


# ----------------------------------------------------------------------------- registry
@dataclass(frozen=True)
class Message:
    can_id: int
    name: str
    sender: str
    decode: Callable[[pd.DataFrame], pd.DataFrame]
    expected_hz: float | None = None


MESSAGES: dict[int, Message] = {}


def _reg(m: Message):
    MESSAGES[m.can_id] = m


for _inv, _node in AMK_NODES.items():
    _reg(Message(0x282 + _node, f"AMK{_inv}_ActualValues1", f"Inverter {_inv} ({AMK_POSITION[_inv]})",
                 lambda d, i=_inv: dec_amk_av1(d, i)))
    _reg(Message(0x284 + _node, f"AMK{_inv}_ActualValues2", f"Inverter {_inv} ({AMK_POSITION[_inv]})",
                 lambda d, i=_inv: dec_amk_av2(d, i)))
    _reg(Message(0x183 + _node, f"AMK{_inv}_Setpoints", "VCU", lambda d, i=_inv: dec_amk_sp(d, i), 100.0))

_reg(Message(0x2FE, "VCU_Display", "VCU", dec_vcu_display, 10.0))
_reg(Message(0x666, "BMS_Fast", "BMS", dec_bms_fast, 10.0))
_reg(Message(0x677, "BMS_Slow", "BMS", dec_bms_slow, 1.0))
_reg(Message(0x420, "BMS_Fault", "BMS", dec_bms_fault))
_reg(Message(0x777, "PDU_Status", "PDU", dec_pdu))
_reg(Message(0x430, "EnergyMeter", "Energy meter", dec_energy_meter))
_reg(Message(0x1806E5F4, "Charger_Control", "Charge controller", dec_charger_ctrl))
_reg(Message(0x670, "IMU_Accel_GPS", "VCU (IMU)", dec_imu_accel, 10.0))
_reg(Message(0x674, "IMU_Euler_Steering", "VCU (IMU)", dec_imu_euler, 10.0))
_reg(Message(0x678, "IMU_Gyro", "VCU (IMU)", dec_imu_gyro, 10.0))


def decode_frames(frames: pd.DataFrame) -> dict[str, pd.DataFrame]:
    """Decode every known ID. Returns {message name: DataFrame}. Unknown IDs are skipped."""
    out = {}
    if frames is None or frames.empty:
        return out
    for can_id, grp in frames.groupby("id", sort=True):
        m = MESSAGES.get(int(can_id))
        if m is None:
            continue
        df = m.decode(grp.reset_index(drop=True))
        df.insert(1, "bus", grp.bus.to_numpy())
        out[m.name] = df
    return out


def to_timeseries(decoded: dict[str, pd.DataFrame], rate_hz: float = 10.0, t0: float | None = None) -> pd.DataFrame:
    """Merge all decoded messages onto a common time base (last-value hold, max 2 s)."""
    if not decoded:
        return pd.DataFrame()
    tmin = min(d.t.min() for d in decoded.values()) if t0 is None else t0
    tmax = max(d.t.max() for d in decoded.values())
    grid = pd.DataFrame({"t": np.arange(tmin, tmax, 1.0 / rate_hz)})
    res = grid
    for name, d in decoded.items():
        d = d.drop(columns=["bus"]).sort_values("t")
        res = pd.merge_asof(res, d, on="t", direction="backward", tolerance=2.0,
                            suffixes=("", f"__{name}"))
    # 0x666 (10 Hz) and 0x677 (1 Hz) share signal names: 0x666 keeps the plain name,
    # 0x677 copies are kept for cross-checking with a "_677" suffix.
    res = res.rename(columns={c: c.split("__")[0] + "_677" for c in res.columns if c.endswith("__BMS_Slow")})
    res.insert(1, "time_s", res.t - tmin)
    return res
