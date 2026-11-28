# FE-02 CAN matrix (as implemented in the `firmware` branch firmware)

Machine-readable version: [`dbc/FE02.dbc`](../dbc/FE02.dbc). Python decoders: [`fe02can/signals.py`](../fe02can/signals.py).
The **transmitting** firmware is treated as the source of truth; receivers that decode differently are listed under *Receiver mismatches*.

Both buses run at **500 kbit/s**. Logger channel names depend on how the USB adapters enumerate. On the car they were:

| Logger channel | Vehicle bus | Nodes |
|---|---|---|
| `can0` | CAN1 – inverter bus | VCU (Teensy 4.1 CAN1) ↔ 4 × AMK inverters |
| `can1` | CAN2 – BMS / dashboard bus | VCU (CAN2), BMS (Teensy CAN1), PDU, dashboard (ESP32) |

> In vehicle log `2026-11-08_08-56-38` the two channels are **swapped**. The decoder works by CAN ID, so this doesn't affect it.

## Messages

All values are little-endian unless marked **BE**. *Rate* is what was measured on the car.

### AMK inverters (CAN1)

Node addresses come from `AMK_Address.h`: INV1 = 1, INV2 = 2 (front), INV3 = 5, INV4 = 6 (rear).

| ID | Name | Sender | Rate | Bytes |
|---|---|---|---|---|
| 0x283 / 0x284 / 0x287 / 0x288 | Actual Values 1, INV1/2/3/4 | INVn | 100 Hz | 0-1 Status word (bit 8 SystemReady, 9 Error, 10 Warn, 11 QuitDcOn, 12 DcOn, 13 QuitInverterOn, 14 InverterOn, 15 Derating) · 2-3 ActualVelocity int16 [rpm] · 4-5 TorqueCurrent int16 [raw, ×107.2/16384 A] · 6-7 MagnetizingCurrent int16 |
| 0x285 / 0x286 / 0x289 / 0x28A | Actual Values 2, INV1/2/3/4 | INVn | 100 Hz | 0-1 TempMotor int16 [0.1 °C] · 2-3 TempInverter [0.1 °C] · 4-5 ErrorInfo uint16 · 6-7 TempIGBT [0.1 °C] |
| 0x184 / 0x185 / 0x188 / 0x189 | Setpoints, INV1/2/3/4 | VCU | 100 Hz in RTD | 0-1 Control word (bit 8 InverterOn, 9 DcOn, 10 Enable, 11 ErrorReset) · 2-3 TargetVelocity int16 [rpm] · 4-5 PositiveTorqueLimit int16 · 6-7 NegativeTorqueLimit int16 |

`safety_lib.h` has `#define RWD`, so only **0x188/0x189** are sent: rear-wheel drive. The front inverters stay in SystemReady and are back-driven.

Torque limits: AMK units are **0.1 % of Mn** (Mn = 9.8 Nm for the A2370DD). `SimpleTorqueController.h` assumes **0.01 Nm/LSB** (`STC_TORQUE_TO_LSB 100`). The two happen to be within 2 % of each other at Mn = 9.8 Nm, but they are different quantities.

### VCU → dashboard (CAN2)

| ID | Rate | Byte | Signal | Encoding (first_run.cpp `SendDisplayData`) |
|---|---|---|---|---|
| 0x2FE | 10 Hz | 0 | GPS speed | `(uint8) GPS.speed.mps()` → **m/s**, truncated (the dashboard shows it as km/h) |
| | | 1 | motor map | `constrain(motor_map*100, 0, 99)` |
| | | 2 | regen | `constrain(regen_brake*100, 0, 99)`. Always 99 in the logs |
| | | 3 | jolly button | 0/1 |
| | | 4 | APPS | `constrain(apps_clean_percent*100, 0, 99)` [%] |
| | | 5 | brake | 08/11: `constrain(brake*100, 0, 99)` with the **raw ADC**, always 99. **Fixed by 14/11**: real brake %, reading ≈ 9 % at rest (offset) and up to 87 % |
| | | 6 | status low | `statusLow = (statusLow >> i) \| VectorStatusLow[i]`. Broken bit packing, always 0 in the logs |
| | | 7 | status high | hard-coded 0 |

### BMS (CAN2)

| ID | Rate | Byte | Signal | Encoding (BMS `main.ino`) |
|---|---|---|---|---|
| 0x666 `BMS_Fast` | ~9 Hz (period 108 ms) | 0 | status | bit 0 OV, 1 UV, 2 OT, 3 UT, 4 isoSPI/PEC, 5 SDC-open flag, 6 T-warn, **7 SDC voltage sensed** |
| | | 1 | pack voltage | `V − 350` [V], range 350–605 |
| | | 2-3 **BE** | current | `I/0.05 + 32768` (offset binary), 0.05 A/bit |
| | | 4 / 5 | cell V max / min | `(uint8)(V/0.007422 − 2.4)`. **Overflows** (≈ 500 for 3.7 V) and wraps mod 256. Decode with `(raw + 2.4 + 256·k)·0.007422`, k = 2 if raw ≤ 64, else 1 |
| | | 6 | SOC | 0.5 %/bit (voltage-LUT SOC, so it jumps under load) |
| | | 7 | max cell temperature | `0.25·raw + 6.25` [°C] |
| 0x677 `BMS_Slow` | 1 Hz | 0 | status | same bits, **bit 5** = SDC sensed |
| | | 2-3 **BE** | current | plain **int16** × 0.05 A (no offset, unlike 0x666) |
| | | 4 / 5 | cell V max / min | `2.4 + 0.007422·raw` [V] (correct encoding) |
| | | 1, 6, 7 | | same as 0x666 |
| 0x420 `BMS_Fault` | — | 0 | status bitmask | defined but **never seen** on the bus |

### IMU, GPS speed and steering (VCU CAN logger)

Source: the VCU code that ran on 14/11, `FerraraSquadraCorse/FSC-Vehicle-Control-Unit-Code`, branch `DynamicTestsNOAPPS_IMU_log` (72269e9, "added steering log"), `first_run.cpp` → `SendCanLoggerData()`. The messages go out on CAN2 every 100 ms. All fields are little-endian.

**The IDs differ from `CAN Log Decode.pdf`.** In the code, 0x674 carries the Euler angles and the steering, and 0x678 carries the gyro.

| ID | Name | Bytes | Decoding (from the code) |
|---|---|---|---|
| 0x670 | IMU_Accel_GPS | 0-1 / 2-3 / 4-5 accel x / y / z (int16) · 6-7 GPS speed (uint16) | accel = raw / 1000 [g] (milli-g) · speed = raw / 100 [m/s] |
| 0x674 | IMU_Euler_Steering | 0-1 / 2-3 / 4-5 roll / pitch / yaw (int16) · 6 steering (uint8) | raw / 100 [°] · steering = ADC / 4096 × 100 [%] (not an angle yet) |
| 0x678 | IMU_Gyro | 0-1 / 2-3 / 4-5 gyro x / y / z (int16) | raw / 10 [°/s] |

**None of these frames was ever on the bus (08/11, 14/11).** `initCan2()` calls `CAN_2.setMaxMB(2)`, which enables mailboxes 0–1 only. `SendCanLoggerData()` sends on mb2, mb3 and mb4. So `configure_MB` fails ("Errore configurazione mailbox2…4" on the serial port), and `sendMessage` returns `MB_ERR_INVALID_MB`.
**Fix:** `CAN_2.setMaxMB(5)` (or more).

Remaining notes:
* Steering is a single byte, 0–100 % of the full ADC range, so it has about 1 % resolution. It needs a calibration to degrees (record the ADC at full left, centre and full right).
* Yaw as int16 / 100 only spans ±327.67°.

### Other

| ID | Sender | Seen? | Encoding |
|---|---|---|---|
| 0x777 PDU | PDU (`PDU5/pdu5.ino`, fixed 15/11/2026) | only in **simulated** telemetry so far | T water 1/2 = byte × 0.5 °C, flow 1/2 = byte × 0.1 L/min (byte 0 = sensor not valid), V_LV = 10 + byte × 0.1 V, byte 5/6 = PWM fans / pumps (255 = full on, 0 = cut by overvoltage), byte 7 = status: bit0 LV > 33 V, bit1 LV < 10 V, bit2 water ≥ 95 °C, bit3 flow < 2 L/min, bit4 sensor fault, bit5 HV cable ≥ 70 °C |
| 0x430 energy meter | EM | only in **simulated** telemetry | 0 counter · 1 status (1 idle, 3 logging, 8 fault) · 2-3 P int16 × 3 W · 4-5 V int16 × 0.04 · 6-7 I int16 × 0.05 (all LE) |
| 0x1806E5F4 | charge controller → charger | **yes, 14/11** (CAN2, every ~3 s) | bytes 0-1 voltage set-point BE × 0.1 V · 2-3 current set-point BE × 0.1 A · byte 4 bit 0 = stop. On 14/11 always 0 V / 0 A / stop = 1. The BMS uses it to stop balancing (`canRead`), so it is harmless on the car, but it should not be on the bus while driving unless intended. |
| 0x98FF50E5 | charger → controller | no | charger status (BMS & dashboard) |

## Receiver mismatches (bugs)

| # | Where | Problem | Effect | Suggested fix |
|---|---|---|---|---|
| 1 | BMS `canSend_BMS_Fast` bytes 4/5 | `(V/0.007422) − 2.4` instead of `(V − 2.4)/0.007422`. The value overflows uint8 | 0x666 cell voltages are garbage for every receiver | Use the 0x677 formula |
| 2 | VCU `ReadBMSData` current | `0.05*((int16)raw + 32768)` | Correct for I ≥ 0 by accident; **wrong for negative current** (regen/charge) | `0.05*((uint16)raw − 32768)` |
| 3 | VCU `ReadBMSData` temperature | `0.25*(raw + 6.25)` | Reads 4.7 °C low (e.g. 14.6 °C instead of 19.3 °C) | `0.25*raw + 6.25` |
| 4 | VCU `ReadBMSData` cell V | `raw*0.007422 + 2.4` on 0x666 bytes | Garbage (because of #1) | Fix #1 |
| 5 | VCU / BMS | 0x666 current offset-binary vs 0x677 plain int16 | Two encodings for the same quantity | Pick one |
| 6 | Dashboard `CAN.cpp` 0x666 | Reads bytes 4/5 as "I erogata/assorbita" with 0.5 scale. Current: `0.5*(raw − 32768)` | Dashboard shows wrong values (current ×10) | Align with the BMS layout (0.05 A) |
| 7 | Dashboard `CAN::init` | `convertSpeed(250)` = **250 kbit/s**, while the bus is 500 kbit/s | Dashboard can't receive (and may disturb the bus) if it is really built this way | 500 kbit/s |
| 8 | Dashboard 0x2FE | Byte 0 shown as km/h | It is m/s | ×3.6 |
| 9 | VCU 0x2FE byte 5 | Raw ADC × 100 | Brake always 99 % (08/11) | **Fixed on 14/11.** Remaining: ≈ 9 % offset with the pedal released |
| 10 | VCU 0x2FE byte 6 | `(statusLow >> i) \| bit` | Fault bits lost | `statusLow \|= bit << i` |
| 11 | PDU 0x777 | `value*res` instead of `value/res` | 2 °C / 10 L/min / 10 V resolution; dashboard shows ¼, 1/100 and wrong V | Divide by the resolution — **fixed in PDU5 (15/11/2026)**: `codificaCAN()` divides and rounds |
| 12 | BMS `main.ino` | `#define charging` disables both `canSend_BMS_*` calls | The repo build does **not** transmit 0x666/0x677. The car must be running a different build | Check which binary was flashed |
