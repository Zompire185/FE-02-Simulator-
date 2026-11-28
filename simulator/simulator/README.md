# FSAE EV simulator – FE-02 with test data

`FSAE_EV_Simulator.html` is the team's 14-DOF FSAE EV simulator: open it in a browser, no install needed.
This is the team's updated version (FE-02 presets from the TVSD document, Pirelli 185/40 R13 tyre, measured-run import), with its
default **FE-02 test configuration** updated from the November 2026 test data analysed in this repository (`../REPORT.md`).

The file as received from the team is the first commit that touches it in this folder; every data change since is in git history.
The physics fixes from the earlier repo version have been ported into it (next section).

## Physics fixes (ported from the earlier version)

| # | What | Where |
|---|---|---|
| 1 | **Braking limit follows the brake bias.** Without ABS (`tc_on` off) the quasi-static braking limit is set by the axle that locks first: min((front grip − front regen)/bias, (rear grip − rear regen)/(1 − bias)) + regen. With ABS the ideal limit is kept. Before, the driver planned for both axles at the limit whatever the bias, so without ABS it braked later than the car could, locking the rears. | `computeGGV` |
| 2 | **"Riferimento QSS" covers only the timed section**: start-to-finish line for acceleration, the average of the two timed laps for skidpad. It used to include the run-off to a stop. | `speedProfile` |
| 3 | **Acceleration rollout.** The car is staged 0.30 m behind the start line (FS rules); timing starts when it crosses the line. | `buildTrack`, `Simulation` |
| 4 | The unsprung masses' lateral force is counted once (sprung part at the roll centre), as in the quasi-static model. | `Simulation` |
| 5 | The standing-start first lap uses the same driver margin as the other laps. | `speedProfile` |

The team's own rear-wheel-drive option, tyre radius and mechanical drag already covered the other changes of the earlier version.

Effect (before → after the port):

| Preset | Acceleration | Skidpad | Autocross | Endurance flying lap |
|---|---|---|---|---|
| FE-02 tests (no ABS), GPS track | 8.41 → 7.85 s | 6.18 → 6.18 s | 35.11 → 34.66 s | 32.58 → 31.94 s |
| FE-02 TVSD (ABS on), generated track | 4.54 → 4.24 s | 5.87 → 5.87 s | 46.20 → 46.18 s | – |
| Generic, generated track | 3.83 → 3.60 s | 4.52 → 4.50 s | 34.22 → 34.12 s | – |

The FE-02 lap gain comes from fix 1 alone (reverting it gives 32.62 s): with 58 % front bias and no ABS, the virtual driver now plans braking the car can actually achieve.

## What the test data changed

The preset menu (step 1 · Setup → *Preset vettura*) has three cars. The defaults are **FE-02 · configurazione dei test di nov. 2026**.
Each parameter carries a source badge: green *telemetria FE-02* = from the logs.

| Parameter | Team file | Now (tests) | Source |
|---|---|---|---|
| Car mass (no driver) | 313.2 kg (TVSD) | **300.9 kg** | Team weighing 15/11/2026. 380.3 kg with driver is the mass the 10.9 Nm torque calibration was fitted with (REPORT 4.8) |
| Max motor speed | 20 000 rpm (TVSD) | **18 600 rpm** | VCU `Max_Spd` |
| Power limit / endurance | 80 / 65 kW | **40 / 40 kW** | VCU `STC_POWER_LIMIT_W 40000`; measured peak 37.6 kW / 74 A |
| Cell R0 + R1 | 10 + 4 mΩ (estimate) | **9 + 3 mΩ** | Pack fit 0.52–0.62 Ω on both days → (9 + 3) × 144 / 3 = 0.576 Ω |
| HV auxiliaries | 450 W | **0 W** | LV runs from its own 8S12P battery (7–8 A at 28.8 V measured) |
| TC / ABS | on | **off** | Not in the test VCU (64 wheelspins > 30 % in one run) |
| Ambient / cells / coolant at start | 25 / 30 / 30 °C | **12 / 20 / 20 °C** | November test days; cells 19–22 °C, motors 20–25 °C at session start |
| Initial SOC | 100 % | **74 %** | Pack at rest 565 V = 3.92 V/cell before the 08/11 afternoon session → 74 % on the simulator's OCV curve |
| Autocross/endurance track | generated FS layout | **FE-02 test track (GPS)** | GoPro GPS GH010117, 08/11 run 20 lap 12 (358 m, 32.83 s); the driven line, no racing-line optimisation |

**GPS test track.** It is built in and is the default for autocross and endurance (*Tracciato autocross/endurance* → *Pista di prova FE-02*).
Menu **⋯ → 🏎️ Setup FE-02 · pista GPS** loads the test preset with a 4-lap endurance on it.
Every GoPro clip of both test days follows this layout (median 1.3–2.4 m from this line). Lap 12 of run 20 is the fastest lap recorded; the best on 14/11 was 36.47 s (GH010119).

Already in the team file and confirmed by the data: RWD (INV3/INV4 only), 10.9 Nm per motor, regen off, TV off, gear 14.5, rolling radius ≈ 231 mm
(the model gives 230.7 mm; fitted 228–232 mm), 144 cells in series, 3P × 5 Ah (14–19 Ah estimated from charge drawn), mechanical drag 230 N + rolling (coast-down ≈ 300 N at 10–40 km/h).

The **TVSD design preset** keeps the design values (313.2 kg, 20 000 rpm, 80 kW, TC on, race temperatures, 100 % SOC, 4WD, 21 Nm, regen, TV).
The battery resistance and LV load are shared, since it's the same pack and LV system. Its results match the team file within 0.3 %.

## Real lap overlay

Button **📊 Giro reale FE-02** (step 3 · Telemetria, after a simulation) overlays the real lap 12 of run 20 (08/11/2026) on the simulated run.
The same data is in `FE02_measured_2026-11-08_run20_lap12.csv`, which the *Importa run misurato* button also reads.
It has 10 Hz CAN data aligned with the GoPro GPS (`fe02can.gopro.align`, offset −1.62 s):

* speed and longitudinal acceleration from the undriven front wheels; GPS speed in `gps`;
* pack voltage, current (−1.3 A zero offset removed) and power from the BMS; min cell voltage, max cell temperature;
* APPS, motor speeds, calibrated wheel torque (`wt3/wt4`), rear motor and IGBT temperatures;
* position, yaw rate and lateral acceleration from GPS (smoothed over 0.5 s, still noisy: p95 0.84 g).

Brake pressure is missing: the brake byte was stuck at 99 % on 08/11.

## Validation (test configuration, FE-02 test track)

| | Simulated | Measured |
|---|---|---|
| Flying lap (endurance, laps 3–4) | 31.94 s | 32.83 s (best lap, run 20) |
| Standing-start lap (autocross) | 34.66 s | – |
| Top speed on the lap | ≈ 77 km/h | 73.7–75 km/h |

Speed traces match closely along the whole lap (overlay above). The simulated driver is 2.7 % faster, mostly in the corners: it drives at 94 % of the grip limit, the real driver didn't. Results with this preset: acceleration 7.85 s, skidpad 6.18 s.

## Still estimates

* **Tyre grip** `mu_scale` 0.7: the real driver wasn't at the limit, so the tests can't calibrate it. A skidpad run with an IMU would.
* **Brake bias** 58 % (TVSD): the rears locked first on 08/11 (118 rear lock-ups in one run), which suggests a more rear-biased real balance.
* **Aero**: TVSD values. The coast-downs only reach 40 km/h, so they don't resolve CdA; check whether the wings were fitted during the tests.
* **Weight distribution, inertias**, and the rear-motor thermal model: not checked against the measured heating (20 → 85 °C in 10 min of pulls on 08/11).

`FE02_setup.json` and `FE02_track_Ferrara_2026-11-08_run20_lap12.csv` were made for the earlier simulator version.
The track is now built in; don't load the old setup JSON into this version (different mass convention).
