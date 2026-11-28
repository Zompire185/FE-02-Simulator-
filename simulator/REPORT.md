# FE-02 – CAN data analysis, test day 08/11/2026

All numbers in this report are reproducible with `./scripts/fetch_data.sh && python3 scripts/analyze.py`.
The firmware the decoding is based on, and the bugs found in it, are in [docs/CAN_MATRIX.md](docs/CAN_MATRIX.md).
Times are CET.

## TL;DR

1. **Two dynamic sessions with real driving, rear-wheel drive only.** The front inverters (INV1/INV2) were never switched on and were back-driven up to 12.6 krpm.
   **117 traction pulls**, peak **37.6 kW / 74 A** from the pack, top speed **≈ 76 km/h** (from the front wheels, gear ratio 14.5), no regen (the negative torque limit is always 0).
   RWD is the intended configuration for now.
2. **Both rear inverters faulted three times: 13:13:32, 13:24:52 and 13:28:07** (ErrorInfo **3587** on INV3 and INV4 at the same instant each time).
   Every time, the VCU **stopped sending setpoints 62–64 ms before the fault**, and APPS was forced to 0 at the same moment. The VCU leaves RTD with the inverters still enabled.
   No `ErrorReset` is ever sent; the error only clears with a power cycle.
3. **The VCU drops off CAN2 five times, for about 4.5 s each.** During those drops the BMS has no node to ACK its frames and retransmits one frame continuously (≈ 3,800 frames/s, 100 % bus load).
   A consistent 4.5 s silence looks like a **VCU reset/brown-out**. Check the LV supply and the watchdog.
4. **The rear wheels lock under braking, again and again:** 118 rear lock-ups (wheel < 15 % of the fastest wheel for ≥ 50 ms) in the 15:53 run, against 2 short front ones.
   The rears lock first, which suggests a **rear-biased brake balance** and is a spin risk. Check the brake bias. Brake pressure isn't usable on CAN today (the 0x2FE brake byte is always 99 %).
5. **The pack works hard:** fitted pack resistance is about **0.52–0.62 Ω** (about 4 mΩ for the weakest cell group). The min cell sags to **3.16 V** at 74 A, at about 45 % SOC.
   Before a race-pace endurance you need to know the cell undervoltage threshold.
6. **Rear motors heat fast:** 20 → **85–87 °C** in 10 min of pulls (≈ 6 °C/min on average), slowing to ≈ 1.4 °C/min at the end with no plateau yet. IGBTs reached 62 °C, cells 28 °C.
7. **Several CAN encoding bugs** mean the dashboard and the VCU see wrong BMS, PDU and brake values. The VCU shows GPS speed in m/s labelled km/h, and the brake byte is always 99 %. See the bug table in the CAN matrix.
8. **Data quality:**
   - Pit session `10-40-02`, and the first 48 s of `11-09-40`, are a **simulated telemetry stream**, not the car. The analysis drops them automatically.
   - Telemetry lost **10.9 %** of packets in the late-morning session and < 0.3 % in the others.
   - 12 of 20 log sessions are empty.

---

## 1. Data inventory

| Side | Session | Real data | What it is |
|---|---|---|---|
| vehicle | 2026-11-07 23:24, 23:30, 23:48; 11-08 00:03 | 0 | Logger bench sessions, no bus traffic. The loopback self-tests (`loopback_*.json`) pass up to 75 % bus load, but the 10-min soak tests lost 16 % of frames: a logger bench issue |
| vehicle | 08:56, 09:02, 09:04 | 2.5 + 2 + 2 min | **Static:** HV up (577 V, SOC ≈ 80 %), inverters in SystemReady, APPS off or small. CAN channels swapped in the 08:56 file |
| vehicle | 10:31 | 4.3 min | **Static APPS test:** pedal pressed repeatedly, APPS 0→99 % |
| vehicle | 10:43 | 14.3 min (2 runs, 12 min gap) | Static, HV up, nothing actuated |
| pit | 10:29, 10:32, 10:44, 10:46, 10:49, 11:07, 11:09:09 | 0 | Receiver started with no sender (some on port 5006 instead of 5005) |
| pit | 10:40 | 0 (**2.7 min simulated**) | **Simulator.** The same 30 s drive cycle repeats, both rear motors read identical rpm, the energy meter (0x430) and PDU (0x777) are present, and frame batches share one timestamp |
| pit | 11:09 → 13:28 | 18.7 min real (+48 s simulated at start) | **Dynamic 1:** 33 pulls, RWD, rear inverter faults at 13:13:32, 13:24:52, 13:28:07 |
| pit | 15:10 | 7.3 min | **Static:** HV up, APPS sweeps, inverters off |
| pit | 15:18 → 16:15 | 33.3 min real | **Dynamic 2:** 84 pulls, 10 min of continuous repeated accelerations from 15:53 |

Full per-session numbers: [reports/sessions.csv](reports/sessions.csv). Rates and gaps per CAN ID: [reports/message_rates.csv](reports/message_rates.csv).

## 2. Method

* `fe02can/logs.py` parses the candump logs (`all_buses.log`) and `session.json`, then cleans the frames:
  * **Simulator detection:** a run is flagged when more than 50 % of consecutive frames share an identical timestamp. Real CAN frames are serialised on the wire and never share one; in the real runs this fraction is < 0.2 %.
  * **Retransmission removal:** a frame identical to the previous frame with the same ID, less than 0.8 ms later (one frame time is 0.26 ms), is an automatic CAN retransmission and is dropped (≈ 92,000 frames in total).
* `fe02can/signals.py` decodes every ID according to the **transmitting** firmware, including the wrapped 0x666 cell-voltage bytes. `dbc/FE02.dbc` is the same definition for SavvyCAN or cantools, cross-checked against the Python decoder.
* `scripts/analyze.py` puts everything on a 10 Hz grid (last value held, never across a gap > 2 s), then writes the summaries and figures in `reports/`.

## 3. Dynamic sessions

![Dynamic 2 main run](reports/figures/pit_2026-11-08_15-18-17_run8.png)

| | Dynamic 1 (11:09–13:28) | Dynamic 2 (15:18–16:15) |
|---|---|---|
| Pulls (pack I > 10 A for > 1 s) | 33 | 84 |
| Peak pack current / power | 68 A / 36.0 kW | 74 A / 37.6 kW |
| Traction energy in pulls | ≈ 0.43 kWh | ≈ 1.57 kWh |
| Pack V at rest → min under load | 573 → 524 V | 561 → 485 V |
| Min cell voltage | 3.57 V | **3.16 V** |
| BMS SOC (voltage based) | 79 → 70.5 % | 71 → 45 % |
| Max rear motor rpm (wheelspin spikes) | 18.7 k | 18.8 k |
| Top speed (front wheels, ratio 14.5, r = 0.231 m) | 63 km/h | **76 km/h** |
| GPS speed max (0x2FE, m/s × 3.6, truncated) | 61 km/h | 72 km/h |
| Distance driven | 3.5 km | 6.4 km |
| Rear wheel lock-ups / wheelspin events | 6 / 9 | 118 / 64 |
| Max motor temperature (rear / front) | 53.9 / 37.2 °C | **87.5** / 57.5 °C |
| Max IGBT / cell temperature | 38.7 / 20.8 °C | 61.8 / 28.0 °C |
| Positive torque limit max | 1000 (= 100 % Mn) | 1000 |
| Negative torque limit | always 0, so no regen | always 0 |

Per-pull tables: [pulls 11:09](reports/pulls_pit_2026-11-08_11-09-40.csv) · [pulls 15:18](reports/pulls_pit_2026-11-08_15-18-17.csv).

![pulls](reports/figures/pit_2026-11-08_15-18-17_pulls.png)

### 3.1 Battery

* **Pack resistance.** A per-run fit of V = OCV(t) − R·I on the synchronous 0x666 V/I pairs gives **R ≈ 0.52–0.62 Ω** for the pack and **≈ 4 mΩ** for the min-cell channel (fit RMSE 1.4–1.7 V, about the 1 V resolution of the signal).
  The pack runs **≈ 145 cells in series** (V_pack / mean cell V at rest), probably 144s. 144 × 4 mΩ ≈ 0.58 Ω, which is consistent.
  At 74 A the pack loses ≈ 40 V (≈ 3 kW of heat), and the weakest cell drops ≈ 0.3 V below its rest voltage.
* **Min cell under load** fell steadily through Dynamic 2: ≈ 3.75 V on the first pulls, 3.16 V on the last (see the right-hand plot above).
  At the same current, a full endurance would reach a typical 3.0 V UV limit well before the pack is empty. **The UV threshold and power limit need to account for this sag.**
* **SOC from the BMS is a voltage lookup on the loaded cell**, so it drops 5–15 % during every pull and recovers afterwards (black trace). Don't use it for energy management. Coulomb counting on 0x666 gives 1.5 Ah (Dynamic 1) and 4.0 Ah (Dynamic 2).
* **Current-sensor zero offset.** With everything idle, the pack current reads **+1.3 A** (steps of 0.65 A), i.e. about 0.75 kW of phantom draw. Calibrate it out, or the coulomb counting will drift by about 1.3 Ah per hour.
* Pack-polarisation plots: [Dynamic 1](reports/figures/pit_2026-11-08_11-09-40_pack_VI.png), [Dynamic 2](reports/figures/pit_2026-11-08_15-18-17_pack_VI.png).

### 3.2 Drivetrain

* **Rear-wheel drive only** (`#define RWD` in `safety_lib.h`): setpoints go only to 0x188/0x189 (INV3/INV4). INV1/INV2 stay in SystemReady and were **back-driven** to ±12.6 krpm (opposite signs = mirrored mounting).
* **Speed calibration.** With the team's gear ratio of **14.5** and the tyre datasheet (185/40-13 slick, Ø 474.6 mm @ 2 bar, free radius 0.237 m), the undriven front motors were fitted against GPS speed.
  GPS lags by **≈ 1.7–1.8 s** (corr. 0.95), and the 0x2FE byte is floor(m/s), so +0.5 m/s is added before the fit and only ≥ 7 m/s is used.
  The fit gives **≈ 602–606 rpm per m/s → effective rolling radius 0.228–0.230 m** (≈ 3 % below free radius, as expected for a loaded tyre). That confirms the 14.5 ratio.
  `fe02can/vehicle.py` uses r = 0.231 m. **Vehicle speed = front wheel speed** (GPS is slow and truncated). It is wrong only while the fronts are locked (rare, see 4.4).
* **Traction.** Rear/front speed ratio: median 1.006, 95th percentile 1.12. The rear spikes up to 18.8 krpm (≈ 113 km/h at the tyre) are **wheelspin** on hard launches: 64 events > 30 % slip in the 15:53 run. There is no traction control in the current code.
* **Longitudinal acceleration** from the front-wheel speed (0.3 s smoothing): peak ≈ 0.34–0.36 g per pull.
* **Torque.** The torque limit goes up to 1000 (= 100 % Mn ≈ 9.8 Nm per AMK units; the VCU code assumes 10 Nm). Measured torque current then sits at **≈ 42–46 A**.
* **The AMK `Derating` status bit is set > 99 % of the time on all four inverters**, even idle and cold. Check the derating parameters in AIPEX (DC-bus voltage window, temperature or power limits). Some limitation may be active all the time.
* **The front motors heat up with no current:** 22 → 57 °C while back-driven (Iq ≈ 0), still rising ≈ 2.9 °C/min at the end, faster than the rear motors by then. Likely iron/bearing losses from back-driving at up to 12.6 krpm, plus warm shared coolant. Keep it in mind for thermal budgeting.

### 3.3 Thermal

* Rear motors: 21/25 → 80/85 °C over the 10 min of repeated pulls in Dynamic 2 (session max 87.5 °C). That is ≈ 6 °C/min on average, slowing to **≈ 1.4 °C/min in the last 3 min** with no plateau yet. A 22 km endurance at this duty cycle needs the motor derating threshold checked against this trend. Check the cooling loop.
  (The PDU coolant temperature/flow message 0x777 never appeared on the real bus.)
* Inverter cold plates 38 °C, IGBTs 62 °C max, cells 28 °C max: comfortable.
* AMK motor temperature reads **−88 °C during the first ≈ 7 s after every inverter power-up**. That's a sensor initialisation artefact; the analysis filters it out (< −40 °C).

## 4. Events and anomalies

### 4.1 Rear inverter faults (13:13:32, 13:24:52, 13:28:07)

| Fault | Last setpoint before fault | APPS just before | Pack I | ErrorInfo |
|---|---|---|---|---|
| 13:13:32.822 | 62 ms | 99 → 75 → 61 → **0** | 57 A | 3587 (INV3 + INV4) |
| 13:24:52.325 | 63 ms | 33 → 22 → 11 → **0** | 11 A | 3587 (INV3 + INV4) |
| 13:28:07.793 | 64 ms | 54 → 25 → **0** | 3 A | 3587 (INV3 + INV4) |

The same sequence happens all three times. The first one in detail:

| t − t_fault | What happens |
|---|---|
| −1.0 s | APPS 99 %, pack current 56 A, both rear inverters InverterOn |
| −0.5 s | APPS drops to 75 %, then 61 % (−80 ms) |
| **−72 ms** | **Last setpoint frame 0x188/0x189** (control word 0x0700, torque limit 619) |
| 0 | INV3 **and** INV4: `Error` bit set, InverterOn cleared, ErrorInfo **3587 (0x0E03)** |
| +19 ms | 0x2FE: APPS = 0 |
| afterwards | Setpoints resume with InverterOn/DcOn/Enable, **ErrorReset never sent**. The error stays until the car is power-cycled (13:14:06 / 13:25:57 / end of log) |

Setpoints are only sent in `STATE_RTD`. The VCU left RTD with the inverters still enabled, the inverters lost their setpoint stream, and both tripped at once. This looks like the AMK setpoint-timeout behaviour; confirm what 3587 means in the AMK diagnostic list.

Possible trigger: `CheckAPPSImplausibility()` now faults on the **first** sample with > 10 % deviation, because the 100 ms persistence counter is commented out. That makes it very sensitive during fast pedal movement.
`vcu_status_low` (0x2FE byte 6) would show which fault it was, but its packing is broken (always 0).

Suggested fixes:
* Fix the status byte.
* Restore the 100 ms persistence.
* On any RTD exit, explicitly send zero torque and clear `InverterOn`/`Enable` before stopping the setpoints.
* Implement the error-reset sequence.

### 4.2 VCU disappears from CAN2 (five times)

| Time | VCU silent | BMS during the silence |
|---|---|---|
| 13:23:25 | 4.5 s | 0x666 retransmitted back to back |
| 15:17:39 | 4.6 s | 0x677 retransmitted ≈ 17,000 times (3,817 frames/s) |
| 15:29:30 | 4.6 s | 0x666 storm |
| 15:32:15 | 4.5 s | 0x666 storm |
| 15:40:09 | 3.9 s | 0x666 storm |

The inverters keep transmitting normally at 100 Hz, so this isn't a logger or telemetry gap. 0x2FE simply stops.
Because the silence is always about 4.5 s, it looks like a VCU reboot (`setup()` + sensor init) or a CAN2 transceiver power loss. Check the VCU LV supply, connectors and reset cause.

While the VCU is gone, the BMS is the only active node on CAN2, so its frame is never ACKed. It retransmits forever and blocks its other message.
The same thing happens for ≈ 120 ms at **every power-up** (≈ 470 copies of 0x677 before the VCU boots); that part is harmless.

To see these events in future logs, enable error-frame capture: `ip link set canX type can berr-reporting on` plus `candump -e`. `bus_errors.txt` is empty today, probably because the logger is listen-only with no error reporting.

### 4.3 Telemetry and logging

* The telemetry link lost **10.9 %** of UDP packets in Dynamic 1 (18,623 packets, 1 sender restart) and ≤ 0.3 % in the others. Gaps over 50 ms in the setpoint stream are telemetry gaps (the AMK frames are missing too), except at the three fault times.
* **The car logger and pit receiver clocks may not be synced** (team), and the two logs never overlap in real data. Treat cross-log time comparisons as unreliable until the clocks are synced (e.g. NTP/GPS time on both).
* BMS 0x666 runs at **≈ 8.8 Hz** (108 ms period, i.e. 100 ms + loop time, plus some skipped cycles) instead of 10 Hz, and 0x677 at 0.97 Hz. VCU 0x2FE is 10.0 Hz and AMK messages 100.0 Hz.
* Within the logs, 0x420 (BMS fault), 0x777 (PDU) and 0x430 (energy meter) **never** appear on the real bus. 0x777 and 0x430 show up only in the simulated stream. Either the PDU is not connected to CAN2 or it is not transmitting.

### 4.4 Wheel lock-ups under braking

`fe02can.analysis.wheel_events()` works on the 100 Hz AMK speeds. A **lock-up** is a wheel below 15 % of the fastest wheel, with that wheel above 20 km/h, for ≥ 50 ms. **Wheelspin** is a rear wheel more than 30 % above the faster front wheel.
Full lists: [11:09](reports/wheel_events_pit_2026-11-08_11-09-40.csv) · [15:18](reports/wheel_events_pit_2026-11-08_15-18-17.csv).

* **15:53–16:03 run:** 118 rear lock-ups (85 on INV3, 33 on INV4), up to 1.5 s long, from up to 65 km/h. Only 2 front events, both short. Almost every braking phase shows the rears locking, releasing and locking again.
* Example at 16:03:22.5: the fronts slow from 63 to 40 km/h (≈ 0.4 g) in 1.6 s, while **both rears drop to 0 within 0.6 s** and stay locked about 1.5 s.
  The rear inverters are on with Iq ≈ 0 and a torque limit of 0, so the motors aren't braking. The lock comes from the hydraulic brakes.
* At 12:28:52 the rears locked from about 37 km/h. At 12:29:11 **all four** wheels locked from about 45 km/h (rears first, fronts 0.4 s later), while GPS still showed about 40 km/h.

**Conclusion:** the brake balance is too far to the rear for this grip level and driver input. Rears locking first makes the car unstable under braking.
Check the brake bias and the rear line pressure, and fix the 0x2FE brake byte so brake pressure is logged.

### 4.5 Gearbox (riduttore) casing temperatures (PicoLog TC-08, branch `picolog-temperatures`)

These are type-K thermocouples on the **casing of the four gearboxes**, plus two in the service box (scatola servizi), at 1 sample/s. They were logged from 11:20 to 13:39 and from 15:10 to 16:14.
Channel 7 is the **rear-right brake line temperature** (team). It was open on 08/11 (it tracks the open channel 8 within 0.5 °C all day) and connected on 14/11 (see 4.6); the reader detects this per day.
Channel 8 is not connected. The two 08/11 `.picolog` files are two saves of the same capture (the afternoon one contains the morning one), and the 14/11 file continues that same capture.

![temps](reports/figures/temps_2026-11-08.png)

| Run | Ant. SX | Ant. DX | Post. SX | Post. DX |
|---|---|---|---|---|
| 11 (13:07) | 29.0 °C | 27.1 °C | 31.9 °C | 30.5 °C |
| 20 (15:53) | 39.3 °C | 40.7 °C | **53.7 °C** | 48.5 °C |

(max per run; full table in [reports/temps_runs_2026-11-08.csv](reports/temps_runs_2026-11-08.csv))

* **Clock alignment.** PicoLog uses the laptop clock. The casing heating rate follows the CAN pack power with a ≈ 6 s lag (cross-correlation 0.75 on Post. SX).
  So the clocks agree within a few seconds, and part of the lag is heat soak through the casing. The data can be overlaid; the telemetry page shows it under each run.
* **Gearbox heating.** In run 20 the rear casings went 17 → 54 / 48 °C in 10 min of pulls and the fronts 17 → 39 / 41 °C. The **front gearboxes heat as well**, although they transmit no torque: they're back-driven together with the front motors at up to 12.6 krpm.
  This is the same churning/bearing loss that heats the front motors to 57 °C. If RWD stays the plan, decoupling or removing the front drive for tests would save that energy and heat.
* **Rear SX is ≈ 5 °C hotter than rear DX**, and the two behave differently. Post. SX (and both fronts) follow traction power (correlation 0.54–0.74, ≈ 0 with braking).
  **Post. DX follows braking instead** (0.44 vs 0.17 with traction). That points to heat from the rear-right brake disc/caliper reaching that thermocouple, or a different mounting position. Worth checking the sensor position and that brake for drag.
  It fits the rear-biased braking and rear lock-ups in 4.4.
* **Service box (scatola servizi) channels look wrong:** 0–14 °C with large swings while the car is parked, at a time when the inverter cold plates read 13–14 °C. Check those thermocouples and their connections.
  (On 08/11 the open channels 7/8 read 15–19 °C, which is the logger's own cold-junction temperature, not ambient.)
* Single spike on Ant. DX at 11:44 (35 °C, car parked), probably the sensor being handled.

## 4.6 Test day 14/11/2026

Data used:
* **Vehicle-side CAN log** `2026-11-14_09-14-19` (on `main`): the logger ran 09:14–12:51, with CAN traffic from 10:25:51 to 12:37:44.
  can1 had disappeared from the logger by the end (`operstate: missing`), so check the USB adapter.
* **Pit-side telemetry** `Pit-side 2026-11-14_10-17-50.7z` (on `main`): session `10-15-30` is empty, and `10-17-50` runs 10:17–12:58.
  The telemetry forwards the car logger's own timestamps (rounded to ~1 µs), so it is a remote copy of the same frames. The analysis uses the car log, and the pit copy only serves the coverage check below.
* **PicoLog capture** `Test Nov 14, 2026 12-58-31 PM.picolog.tar` (on `picolog-temperatures`): 09:17–12:52, the four gearbox casings plus the service box.
* `firmware`: the 14/11 upload is identical to the previous files. `gopro-telemetry` has no GoPro data yet.

| Run | Time | Distance | Top speed | Peak power / current | SOC | Min cell | Max motor | Max gearbox | Rear lock / spin |
|---|---|---|---|---|---|---|---|---|---|
| 5 | 11:53–11:58 | 1.3 km | 47 km/h | 26.1 kW / 49 A | 74 → 69.5 % | 3.62 V | 40.9 °C | 23.3 °C | 4 / 6 |
| 6 | 12:08–12:15 | 0.02 km | 13 km/h | 4.8 kW / 9 A | 71 → 71 % | 3.80 V | 30.9 °C | 23.0 °C | 0 / 0 |
| 7 | 12:17–12:24 | 2.7 km | 69 km/h | 31.4 kW / 61 A | 71 → 63 % | 3.45 V | **66.4 °C** | **36.2 °C** | 0 / 22 |
| 8 | 12:31–12:34 | 0.6 km | 72 km/h | 32.5 kW / 63 A | 64 → 60 % | **3.39 V** | 49.9 °C | 34.0 °C | 5 / 5 |

Run numbers match the telemetry page and `reports/FE_02_Test_sheets_2026-11-14.xlsx`. In total: 56 pulls, 4.6 km, RWD with the same torque limit (up to 100 % Mn) and no regen.

* **No inverter faults.** The VCU never stopped the setpoint stream while the inverters were on.
* **Rear lock-ups dropped a lot:** 9 rear events in 4.6 km (≈ 2/km), against ≈ 20/km in run 20 on 08/11.
  **The brake byte now works** (see below), and every lock-up came with **hard braking, 60–87 % brake**. Was the brake bias changed between the tests?
* **VCU dropouts on CAN2 again:** 10:27:07 (3.9 s), 12:09:07 (3.9 s), 12:17:15 (4.5 s), 12:31:17 (**8.5 s**).
  On both days, all 9 dropouts happened **with the inverters in standby and the car stationary**, never while driving, typically 1–6 min before ready-to-drive.
  That points to a VCU restart or LV interruption in the pits (manual or not) rather than a failure under load. Was the VCU deliberately power-cycled at those times?
  The BMS retransmission storms during the dropouts are still there (97,000 duplicate frames).
* **Battery:** pack resistance fitted at 0.62 Ω (same as 08/11). The min cell reached 3.39 V at 63 A and 60 % SOC.
* **Thermal:** the rear motors peaked at 66.4 °C and the gearbox casings at 36 °C (≈ 18 → 36 °C in run 7), well below 08/11 run 20 because the runs were shorter.
  Service-box channel SX again swings 5–18 °C while DX sits around 10–19 °C: still suspicious.
* **Rear-right brake line temperature** (PicoLog channel 7, connected on 14/11) stays at 14–18 °C through the gentle runs 5 and 6.
  It then climbs **17 → 40 °C during run 7, peaking at 42 °C about 3 min after the run ends** (heat soaking from caliper and disc), rises again in run 8 (max 38 °C) and cools to 24 °C by 12:52.
  Its heating rate follows braking energy with ≈ 30 s lag (correlation 0.32). The 10:14 spike (45 → 8 °C within seconds, car parked) is the sensor being handled.
  Its heating follows braking (correlation 0.26) and not traction (0.07), as a brake-line sensor should.
  It's on the **rear-right** line, the corner whose gearbox casing heated mainly under braking on 08/11 (4.5).
  On 14/11 that gearbox follows traction (0.54) more than braking (0.32) instead. Braking was lighter and rear lock-ups far fewer that day, so the 08/11 effect looks tied to that day's heavy rear braking.
  Fitting the same sensor on the **rear-left** line (or measuring the calipers directly) on the next test would show whether the right-hand brake runs hotter or drags. That would also feed into the ≈ 250 N of mechanical drag measured by coasting (4.8).
* **Speed calibration** gives a rolling radius of 0.232 m, which confirms the gear ratio of 14.5 again.
* **New on the bus: 0x1806E5F4** (charge controller → charger), every ~3 s on CAN2, always 0 V / 0 A / stop. It's harmless (the BMS stops balancing), but it shouldn't be sent while driving unless that's intended.
* **0x2FE:** the brake byte (5) now carries the brake value, with an **offset of ≈ 9 % at rest**. The regen byte is still stuck at 99, and the status bytes are still 0. GPS speed is still in whole m/s.
* **IMU messages** (0x670/674/678) aren't on the bus yet.

**Telemetry link coverage (pit vs car, frame by frame, `scripts/telemetry_coverage.py`)**

* **99.5 % of the car's CAN frames reached the pits, with identical payloads.** The four driving runs arrived at 98.2 % (run 5) and 100 % (runs 6, 7, 8).
* **Missing data comes in short stretches:** 57 of them, median 0.05 s. The longest, 4.9 s at 10:35, was during a static period. Per-ID figures: [reports/telemetry_coverage_2026-11-14_10-17-50.csv](reports/telemetry_coverage_2026-11-14_10-17-50.csv).
* **The receiver's own counter reports 4.5 % of UDP packets lost** (8,351 / 187,257), much more than the 0.5 % of frames actually missing.
  So the lost packets carried few or no frames (heartbeats?), or the counter also counts reordered packets. Check the counter in the telemetry receiver before using it as the loss figure.
* This is a big improvement on 08/11's late-morning session, which reported 10.9 % packet loss and had long outages. With this link, the pit view is reliable enough for live monitoring.

### 4.7 LV battery BMS (14/11/2026, branch `lv-bms-logs`)

The serial log of the LV BMS (`BMSLV`, pack **8S12P Samsung INR21700-40T = 48 Ah, ≈ 1.38 kWh at 28.8 V nominal**, AD7280 cell monitor) was recorded on the same laptop as the on-car CAN logger, so the clocks agree.
The BMS runs the **fixed firmware** (`Firmware/fixed/BMS_LV_v0`, now in `firmware/LV_Dashboard_fix.zip`).
There are four recordings, 09:05–12:51. Reader: `fe02can/lvbms.py`; outputs from `scripts/lvbms.py`: [figure](reports/figures/lvbms_2026-11-14.png), [per-run table](reports/lvbms_runs_2026-11-14.csv). It is also on the telemetry page (LV panels and comparison chart) and in the test sheet.

![lvbms](reports/figures/lvbms_2026-11-14.png)

* **Load:** 7–8 A (≈ 200 W) whenever the car is on, ≈ 3 A in a reduced state (10:29–10:41), with 10–18 A peaks at every switch-on (18.3 A at 12:31).
  The car drew **3.9 Ah / ≈ 180 Wh** in 43 min switched on. That rises to 6.3 Ah over the whole log if the 0.78 A idle reading is real draw rather than offset.
  That is **8–13 % of the 48 Ah pack**. At the 7 A drawn with the car on, a full pack lasts ≈ 6.8 h, and an endurance (≈ 30 min) needs ≈ 4 Ah (≈ 8 %).
  **LV capacity is not a constraint.** The LV battery is never recharged during the test.
  Rest voltage went 29.48 → 28.93 V, and the firmware's SOC 56.9 → 50 %.
* **Cell imbalance: cell 6 is the lowest in every reading** (3.58 → 3.50 V), ≈ 190–210 mV below cell 1 (3.79 → 3.67 V). The balance mask is 0 all day, so the pack never balances, and cell 6 will set the end of discharge.
  The fixed firmware only balances above 4.13 V, i.e. during a full charge. So charge the pack to full to let it balance, and if cell 6 stays low afterwards, check that parallel group's capacity (a weak or disconnected cell among its 12).
* **Temperatures 9–14.5 °C** (sensors 1–24), rising slowly through the morning. Sensors 25, 26 and 29–32 are open (100 °C, ADC ≈ 3), and 27/28 read a constant 5.58 / 44.95 °C. All eight are excluded, consistent with `TEMP_PROTECTION_MASK` in the fixed firmware.
* **LV BMS restart at 10:23:39**, two minutes before CAN traffic starts. The temperature average restarts from an empty buffer (≈ 78 °C for a few seconds), which the reader removes. This is probably the car's LV system being switched on.
* **No BMS faults all day** (the `faults` field is empty). With the fixed firmware this is meaningful: every cell is checked against > 4.20 V / < 3.00 V (latching, output D2) and sensors 1–24 against 60 °C (latching).
  The lowest cell reached 3.50 V, 0.5 V above the trip point, and the warmest sensor 14.5 °C.
* **Measurement limits (from the firmware):** current = −0.15625 × (ADC − 819) A, so 0.156 A resolution, and idle reads 0.78 A (5 counts of offset).
  SOC is linear in the average cell voltage (3.0 V = 0 %, 4.2 V = 100 %), not a real state of charge. It drops under load and recovers.

### 4.8 Torque delivered to each wheel

**Method.** The CAN bus carries no measured torque, so it is derived from the AMK torque current (Iq, Actual Values 1, 100 Hz) in two steps:
1. **Shape.** While a motor is torque-limited, Iq_raw = 6.26 × the commanded limit (0.1 % units) on both inverters, linear from 16 % to 100 % (6.15–6.38 in every bin). The inverters hold torque at the command, and 100 % of the limit = 6260 Iq counts.
2. **Scale.** The vehicle mass is **380.3 kg** (car 300.9 + driver 79.4), plus 4 % for rotating parts. The drag comes from coast-downs on 14/11 (below). Fitting k = (m·a + drag) / force over all clean pulls on both days gives **k = 1.11** (IQR 1.04–1.19; 1.08–1.14 for 0–8 % rotating mass).
   So **100 % of the limit = 9.8 Nm × 1.11 = 10.9 Nm per motor**, about 11 % above the AMK nominal Mn the VCU assumes. Uncertainty ≈ ±7 %. `python3 scripts/wheel_torque.py --calibrate` repeats the fit; it reproduces 1.11 within 2 %.

**wheel torque = Iq_raw × 10.9 Nm / 6260 × 14.5.** The fit is against the car's real acceleration, so gearbox losses are already absorbed.
Constants: `fe02can/vehicle.py`. Per-run tables: [08/11](reports/wheel_torque_2026-11-08.csv), [14/11](reports/wheel_torque_2026-11-14.csv).

| Run | Rear INV3 peak | Rear INV4 peak | Rear axle peak | Mean per rear wheel while driving | Commanded peak |
|---|---|---|---|---|---|
| 08/11 run 9 | 163 Nm | 173 Nm | 334 Nm | 53 Nm | 158 Nm |
| 08/11 run 11 | 169 Nm | 170 Nm | 331 Nm | 66 Nm | 158 Nm |
| 08/11 run 20 | 178 Nm | **192 Nm** | **365 Nm** | **112 Nm** | 158 Nm |
| 14/11 run 5 | 158 Nm | 160 Nm | 311 Nm | 52 Nm | 152 Nm |
| 14/11 run 7 | 162 Nm | 164 Nm | 325 Nm | 104 Nm | 158 Nm |
| 14/11 run 8 | 155 Nm | 157 Nm | 311 Nm | 99 Nm | 149 Nm |

* **Front wheels: 0 Nm** in every run (RWD; front inverters never switched on). They are back-driven and only absorb power.
* At the full command each rear wheel gets **≈ 158 Nm**, i.e. ≈ 315 Nm on the axle and ≈ 1.37 kN tractive force at r = 0.231 m. That is ≈ 0.37 g for 380 kg, minus drag. The two rear wheels match within 1–2 % (same command; no torque vectoring).
* Peaks above the command (up to 192 Nm on INV4 in 08/11 run 20) are short overshoots when the limit steps up. While driving, the motors spend almost all their time at the commanded limit.

**Coast-down drag (14/11, brake byte available).** Stretches with no motor torque, brake released, APPS 0 and no slip, ≥ 1 s, give **≈ 290–320 N at 10–40 km/h** (fit 307 N + 0.157·v², v in m/s), i.e. ≈ 0.08 g of deceleration. Table: [reports/coast_drag.csv](reports/coast_drag.csv).
Tyre rolling resistance for 380 kg is only ≈ 55 N and aero is small at these speeds, so **≈ 250 N is mechanical drag**, about 2 kW at 30 km/h. Prime suspects:
* the **back-driven front motors and gearboxes**: they heat up while back-driven (front motors 57 °C, front gearbox casings 40 °C on 08/11);
* **brake drag**: the rear-right gearbox casing heats under braking (4.5).

Decoupling the front drive for RWD tests and checking the calipers for drag would return most of it.

**Efficiency cross-check.** With the calibrated torque, T·ω of both rear motors / pack electrical power (BMS V×I, 1.3 A offset removed) = **0.78**, rising with speed.
That is plausible for motor + inverter at these operating points, or the BMS current reads a few % high. A clamp-meter check of the BMS current would settle it.

### 4.9 Rear-left gearbox seizure, 14/11/2026 12:33:57

The team reported that the rear-left gearbox locked up at about 12:33 on 14/11 and the car could not be rolled again. The log pins it to **12:33:57.6, in run 8**, and shows that **INV3 drives the rear-left wheel** (INV4 rear right).
Figure: `scripts/gearbox_failure_2026-11-14.py`.

![gearbox failure](reports/figures/gearbox_failure_2026-11-14.png)

| Time | What the data shows |
|---|---|
| 12:33:50–54.4 | Full-throttle pull to 72 km/h, ≈ 145–150 Nm on each rear wheel, both rear wheels normal |
| 12:33:54.6 | APPS → 0, hard braking (brake 19 → 60 %) |
| 12:33:55.2–56.8 | **Both rear wheels lock** for ≈ 0.8 s while the fronts are still at 45–60 km/h (rear-biased braking, 4.4) |
| 12:33:57.2 | Brake released (≈ 9 % = resting value); both rear wheels spin back up to the fronts' ≈ 25 km/h, so the drivetrain is still free |
| **12:33:57.6** | **Rear-left wheel (INV3) drops to 0 and stays there, brake released**; the other three keep turning at ≈ 24 km/h |
| 12:33:58–59.6 | APPS 89 %: **INV3 delivers its full ≈ 141 Nm (wheel) at zero speed**, while INV4 drives normally |
| 12:34:00–04 | The car stops. Further full-torque attempts on both rear wheels do not move it |
| 12:34:27 | Inverters switched off. **No inverter error at any time.** |

**What the data rules in and out**
* **Mechanical, downstream of the motor.** The motor and inverter were healthy: the motor held full torque at standstill without any AMK error. The jam was strong enough to resist > 140 Nm at the wheel, with the inverter's own torque on top of the tyre force.
* **Not overheating, not overload at that instant.** The rear-left casing was at ≈ 32 °C, and torque was ≈ 0 when it seized. A part that is already damaged or loose jamming at low load fits better than a part breaking under load.
* **The brake signal was released.** That rules out the driver's brake, but not a rear-left caliper piston that stayed clamped after the hard stop: the brake signal is measured in the line, not at the caliper. That should be ruled out first.

* **No negative (braking) torque from the inverter caused it.** The negative torque limit sent by the VCU is 0 in every frame on both days, so regen is off.
  The inverters only show brief negative spikes: single 10–20 ms samples, −30 to −37 Nm at the wheel at most, < 1 s per wheel per day.
  They come when the torque command drops to 0 abruptly (the current loop overshoots below zero), on both rear wheels at once and equally. There are two sources:
  * **VCU torque-command "holes" (55–70 % of the spikes):** 784 times on the two driving days, the positive limit sent by the VCU falls to 0 for 1–3 frames (10–30 ms) and then returns to > 50, with the driver still on the throttle.
    The holes cluster at pedal ≈ 25 / 50 / 75 %: 68–81 holes per 1000 frames at commands of 150–250, 450–500 and 700–800 (0.1 % Mn), against 0–6 elsewhere. The APPS byte in 0x2FE reads 0 at 109 of 242 holes.
    Example at 12:33:54.35: command 124 → 0 → 0 → 116 Nm; the wheel torque goes +115 → +16 → −30 → +148 Nm in 30 ms.
    Those pedal positions are exactly the quarter boundaries of `SAFETY::GetPercent()` (safety_lib.cpp): the pedal ADC picks a quarter by `APPS*_QUARTER1/2/3` and only searches that quarter of the LUT. If an ADC value is not found, `ResearchLut()` returns `0.0f`, not −1. That is no APPS fault, just 0 % pedal for one cycle, so 0 torque.
    **Confirmed in the code that ran on 14/11** (`FSC-Vehicle-Control-Unit-Code`, branch `DynamicTestsNOAPPS_IMU_log`, 72269e9). On 08/11 ("added more threshold to the apps lut") three extra 0 % entries were added at the start of both LUTs (115 entries now). That shifted every index by 3, but the quarter constants (`#define APPS1_QUARTER1 1774` etc.) were not updated. `LUT[25]` is now 22 %, not 25 %, and the search for the 25–50 % quarter starts at index 25 (22 %). So these APPS1 ADC values are in no searched range, and `GetPercent()` returns 0 %: **1774–1786 (22–25 %), 1596–1610 (47–50 %) and 1369–1387 (72–75 %)**. APPS2 has the same gaps at 2865–2888, 2590–2610 and 2364–2378. `InitializeSafety()` computes the quarters from the LUT ("dynamic assignment of LUT quarters", 03/11), but into local variables that are thrown away, so the fixed `#define`s are used. On 14/11 the APPS plausibility check is also disabled ("No apps check": APPS1 only), so nothing catches the 0.
  * **Normal lift-off (the remaining 30–45 %):** the command steps from ≈ +130 Nm to 0 when the driver lifts, and the current loop undershoots.
  Around the seizure: −28/−30 Nm for 10 ms on both rear wheels at the 12:33:54.4 lift-off, −5/−7 Nm on the rear right during the spin-up, and nothing on the rear left at or after 12:33:57.6.
  Each hole or lift-off swings both rear gearboxes from ≈ +140 to −30 Nm and back through the gear backlash: a hammering load, at up to ≈ 80 per 1000 frames at those pedal positions. Fix: compute the quarters from the LUT (store them in the class members, not locals) or, better, search the whole LUT, or interpolate, instead of using quarter thresholds; never fall back to 0 % (hold the last value, or count it as an APPS fault). Also rate-limit the torque command down over ≈ 50–100 ms and log the raw APPS1/APPS2 ADC on CAN.

**GoPro GPS check (clip GH010120, HERO8, 18 Hz GPS; `gopro/`, aligned to the CAN log automatically)**
The camera's GPS speed matches the front wheel speed with an RMS error of 0.13 m/s once the logger clock is shifted by −1.44 s (the logger runs 1.44 s behind GPS time). The wheel/GPS speed ratio of 0.997 confirms the 0.231 m rolling radius.
* **The car was moving when the gearbox seized.** It was braking from **72 km/h** at the end of the straight (3.1 s earlier) and was still doing **23.5 km/h** when the rear-left motor speed dropped to 0. It rolled another **14 m** and stopped 4.3 s later.
* **The rear-left wheel was dragged locked over those 14 m.** INV3 stayed at 0 rpm while the car moved. At +1.5–2 s the driver asked for full torque (+140 Nm at each rear wheel), yet the car kept slowing at ≈ 1 m/s². That needs ≈ 800 N of extra drag, about what a sliding tyre gives. So the jam locked the wheel too, not only the motor. **Check the rear-left tyre for a flat spot**, and the hub/driveshaft for the shock.
* **It came 0.5 s after a rear lock-up.** At −1.0 s both rear wheels were locked under braking (brake 39 %, wheels at 0–5 km/h with the car at 34 km/h). At −0.5 s they spun back up to 25 km/h, and the rear left seized right after.
  This is the shock load described below (stop at speed, then sudden spin-up), happening one last time right before the failure.
* **08/11 run 20 (clip GH010117), where most of the rear-left lock-ups happened:** 118 rear lock-ups, all in braking zones. 73 are in the north braking zone (rear left 50, rear right 23), 26 in the south one (20 / 6) and 19 in the turn-around loop (15 / 4).
  Lock-ups start at a median of 39 km/h (90th percentile 54 km/h) by GPS. The rear left locks first or alone in 72 % of them (85 vs 33) at every location. So this points to the rear-left corner itself (brake balance left/right, caliper, or wheel load), not to the track layout.
* **Rear lock-ups vs braking deceleration (GoPro GPS, 08/11 runs 19 and 20).** Each braking phase is GPS deceleration > 0.15 g for > 0.5 s above 8 km/h, with the GPS speed smoothed over 0.3 s.
  * **Run 19** (clip GH010116): no lock-ups. There were only 3 gentle brakings, from ≤ 34 km/h at ≤ 0.28 g. The rears dipped at most to 75–77 % of GPS speed, for 50–70 ms.
  * **Run 20:** 86 braking phases. Rear lock-ups happen in 0/19 phases up to 0.3 g, 16/48 at 0.3–0.5 g, 14/18 at 0.5–0.7 g and 1/1 above 0.7 g. Median peak deceleration is 0.50 g in phases that lock and 0.36 g in those that don't.
  * **So the rears start locking from about 0.3 g and almost always lock above 0.5 g.** A car on slicks should brake at 1.2–1.5 g, so the rear axle runs out of grip at about a third of that.
  * This points to **far too much rear brake bias** (or a rear-heavy hydraulic split / master-cylinder sizing), with the rear left worst. It is the most direct fix for the shock loads on the rear gearboxes.
* **Run 20 lock-ups and wheel spins located with the GPS** (`scripts/lockups_gps.py 2026-11-08 20`, figure `reports/figures/lockups_2026-11-08_run20_gps.png`, table `reports/lockups_2026-11-08_run20_gps.csv`).
  * **Both hairpins are left turns:** the course was driven anticlockwise. In a left turn the rear left is the inside, unloaded wheel.
  * **Lock-ups:** the rear left locks 39 times against the rear right's 7 while turning left. In a straight line it is 43 vs 21, and in right turns 3 vs 5. The rear left also has the longest slides: up to 1.48 s locked at 53 km/h, ≈ 22 m. 27 of the 85 rear-left lock-ups overlap a rear-right one (both rears locked).
  * **Wheel spins (64, a rear wheel > 30 % faster than the fronts):** they are traction spins out of the hairpins, not rebounds after a lock (only 1 of 64 comes within 0.6 s of a lock release). The rear left spins 30 times against 9 in left turns. Peaks reach +20 km/h over road speed (median) and up to +85 km/h, i.e. the motor flares to about 2× road speed and is then caught again.
  * **So the rear left takes most of the shock loads for two reasons:**
    1. **The layout:** all-left hairpins unload it under trail-braking and on corner exit. The two motors get the same torque, and there is no traction control.
    2. **A rear-left bias that remains even in a straight line** (2:1 in lock-ups). This points to a brake balance, caliper or corner-weight difference.
  * Lock-ups per lap peak at 12–17 in laps 5–9, then drop to 4–7. The driver adapted, but never below 2 per lap.
  * **Mitigations:**
    * move the brake bias forward;
    * brake in a straight line before turning in;
    * check the left/right brake balance and the corner weights;
    * add traction control or reduce the inside rear torque in turns (the 0x2FE torque-vectoring flag exists but is not used);
    * on test days, drive the course in both directions.
* The track (map on the telemetry page) is a ≈ 130 m straight with a turn-around loop. The rear lock-ups all fall in the braking zone at the south end, where the seizure happened.

**14/11 run 8 lock-ups and the exact moment of the seizure** (`scripts/lockups_gps.py 2026-11-14 8`, figure `reports/figures/lockups_2026-11-14_run8_gps.png`)
* The run had only 5 rear lock-ups (rear left 4, rear right 1) and 5 wheel spins. The rear right had the two big spins: the wheel at 104–105 km/h with the car at 47–54 km/h, 33 and 17 s before the seizure. The last lock-ups before the failure:

| Time | Event | Brake | Speed (GPS) |
|---|---|---|---|
| 12:33:55.66 (−1.6 s) | **both rears lock**, braking for the south hairpin in a straight line at 0.62 g; 0.93 s (RL) and 1.11 s (RR), sliding 14–17 m | 60 % | 54 km/h |
| 12:33:56.61 (−0.6 s) | short rear-left lock (70 ms) while turning in, lateral 0.23 g | 39 % | 34 km/h |
| 12:33:56.69 (−0.56 s) | **brake released** (9 % = rest) | 9 % | 30 km/h |
| **12:33:57.25** | **seizure: rear left 23 → 1 km/h in 60 ms with the brake off**, in the left hairpin (lateral 0.4 g, rear left on the inside) | 9 % | 24 km/h |
| 12:33:57.37 | rear left rebounds to 14 km/h for ≈ 40 ms, then **0 for good** from 12:33:57.43 | 9 % | 23 km/h |

* **The onset is 12:33:57.25, 0.35 s before the time used above (12:33:57.6, when the wheel was already at 0), and it is not a brake lock-up.**
  * The brake had been released for 0.56 s.
  * The wheel stopped at ≈ 100 m/s² (equivalent at the tyre), a hard mechanical stop.
  * The short rebound looks like a jam that let go once (e.g. a fragment passing through the mesh) before jamming for good.
* **It happened 1.6 s after the double rear lock at 54 km/h**, on the unloaded inside rear wheel in the turn. The pattern is the same as in the 08/11 runs.

**What made the rear-left gearbox different (both test days, before the failure)**
* **2.4× more wheel lock-ups:** 92 lock-ups / 22.5 s locked on the rear left against 39 / 10.3 s on the rear right, mostly in 08/11 run 20.
  Every lock-up stops the wheel through the brake while the motor rotor (geared 14.5:1) is still spinning at up to ≈ 10 000 rpm. Every release spins it back up. Both are shock loads on the gears and bearings.
* **It ran warmer than the rear right under the same torque.** Parked, the two rear casings read the same (−0.2 to −0.8 °C). While driving, the rear left was **+1 to +2 °C** warmer on 14/11 and **+2.6 to +4.6 °C** in 08/11 run 20, with torques matched within 1–2 %.
  Higher internal friction (bearing, gear mesh, lubrication) already on 08/11 is the simplest explanation, unless the thermocouple contact differs.
* **Not over-speed or over-torque:** the rear right saw the higher speeds (18.8k vs 17.0k rpm) and the higher torque peaks (192 vs 178 Nm).
* **14/11 11:30–11:45, before driving:** the rear-left casing dropped 18 → 13 °C while the other three stayed at 17–18 °C, which looks like work or fluid on that corner. Worth checking what was done.

**Likely causes, in order (to confirm at teardown)**
1. **Bearing failure** (planet or output bearing): rising friction (the temperature offset), then debris or a collapsed cage jamming the gear train.
2. **Gear tooth damage from the lock-up shock loads:** a chipped or broken tooth whose fragment wedges in the planetary set.
3. **Lubrication:** low fill, a leak, or the wrong grease/oil. It raises friction and wear, and leads to 1 and 2.
4. **Assembly / retention:** bearing preload or axial play, or a circlip or spacer backing out and jamming the gears. A sudden lock at near-zero load is typical of this.
5. **To exclude first: a stuck rear-left caliper.** Release the caliper (or remove the pads) and see whether the wheel turns.

**At teardown:** check the oil or grease (level, colour, metal particles; a magnet), the planet and sun teeth, all bearings (spalling, discolouration, cage), and the circlips/spacers. Compare with the rear-right gearbox, which saw less lock-up loading and ran cooler.

**To prevent a repeat**
* Move the **brake bias forward** so the rears don't lock first. The rear lock-ups are the main shock-load source.
* Inspect or re-grease all four gearboxes on a schedule.
* Use the **left/right casing temperature difference** as an early warning. On the page, compare "Riduttore post. SX" and "post. DX" in the comparison chart: a rear difference above ≈ 3 °C at matched torque is a reason to inspect.

## 5. Firmware / CAN findings

See [docs/CAN_MATRIX.md → Receiver mismatches](docs/CAN_MATRIX.md#receiver-mismatches-bugs) for the full table (12 items). The ones that matter most on the car:

1. **0x666 cell voltages overflow** in the BMS encoder, so the VCU's min/max cell values are garbage. The VCU also decodes the BMS temperature (−4.7 °C) and negative current wrongly.
2. **0x2FE brake byte** is raw ADC × 100, so it is always 99 %. **The speed byte is m/s**, but the dashboard shows it as km/h.
3. **Dashboard firmware uses 250 kbit/s** on a 500 kbit/s bus, and decodes 0x666 and 0x777 with different layouts and scales from the transmitters.
4. **`brake_plausibility_fault` is never set:** there is no APPS/brake plausibility check (FS rules EV 2.3) in `safety_lib.cpp`.
5. **The BMS repo build has `#define charging`,** which disables CAN transmission. The car is clearly running a different build, so make sure the repo matches what is flashed.
6. **IMU, GPS speed and steering never reach the bus.** The 14/11 VCU code sends them (0x670 accel + GPS speed, 0x674 Euler + steering, 0x678 gyro, every 100 ms; the IDs for 0x674/0x678 are swapped compared with `CAN Log Decode.pdf`). But `initCan2()` calls `CAN_2.setMaxMB(2)`, which enables mailboxes 0–1 only, while `SendCanLoggerData()` uses mb2–mb4. So `sendMessage()` returns `MB_ERR_INVALID_MB` and nothing is sent. Fix: `setMaxMB(5)`. The decoder, DBC and telemetry page already handle the code's layout (CAN matrix).
7. **APPS quarter thresholds out of sync with the LUT** and the **APPS plausibility check disabled** on 14/11. This causes the torque-command holes (4.9).

8. **PDU firmware PDU5 (15/11/2026)** fixes the 0x777 encoding (bug 11: it now divides by the resolution) and adds status bit 4 (sensor fault) and bit 5 (HV cable ≥ 70 °C). All power outputs (pumps, fans) are now always full on, cut only above 33 V. Things to check:
   * **Temperatures below 15 °C count as "sensor not valid".** On a cold morning (≈ 10 °C in November) the coolant reads as faulty: both bytes are 0 and bit 4 is set until the water warms up. A real open/short is already caught by the voltage check, so the 15 °C limit can go down to about −20 °C.
   * **The HV cable temperature is measured but not sent.** There is no byte for it, only the ≥ 70 °C flag. It could replace one of the PWM bytes, which are now constant.
   * **An LV overvoltage (> 33 V) switches off the cooling pumps** while the inverters may still be running. Consider keeping the pumps on, or making the VCU derate on that flag.
   * The analog inputs are remapped compared with the old code (A0 ↔ A5 etc.). Check that the harness matches.
   * The decoder, DBC and CAN matrix now use the fixed layout. The PDU has not been seen on the real bus yet.

## 6. Open questions

* What do the 0x666 status bit 7 / 0x677 bit 5 "SDC sensed" mean in practice? They are set all the time.
* What brake bias was set on 08/11? (to correlate with the rear lock-ups)
* Vehicle mass + driver? It would allow tractive-force / drivetrain-efficiency estimates from the pulls.

Answered: gear ratio 14.5 (team), tyre 185/40-13 slick (datasheet), RWD intentional for now, pit/vehicle clocks not guaranteed in sync.

## 7. Filled test sheet

`reports/FE_02_Test_sheets_2026-11-08.xlsx` is the team template (`FE_02_Test_sheets_v2.xlsx`) filled with what the logs can support: run list, SOC, voltages, temperatures, peak current/power, speed, distance, energy and anomalies.
It has one **"Run N" sheet per dynamic run** (8, 9, 10, 11, 13, 19, 20) and the full **Riepilogo** (21 log segments).
Weather, tyres, setup, driver and lap times aren't in the logs and are left blank. Cell comments give the source of each value. Regenerate it with:
`python3 scripts/fill_test_sheet.py FE_02_Test_sheets_v2.xlsx reports/FE_02_Test_sheets_2026-11-08.xlsx`
