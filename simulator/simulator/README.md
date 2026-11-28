# FSAE EV simulator (team) – fixes, RWD and FE-02 setup

`FSAE_EV_Simulator.html` is the team's 14-DOF FSAE EV simulator: open it in a browser, no install needed.
Online version: **https://claude.ai/artifact/98feVW6kck1p73HwazsTTV**. It is the same file without the HTML head, published with the `downloads` capability so "Salva setup" and the CSV export work.
The first commit in this folder is the file as received. Every change since then is in git history.

## Changes

| # | What | Where (physics) |
|---|---|---|
| 1 | **Braking limit follows the brake bias.** Without ABS, the quasi-static braking limit is set by the axle that locks first: min((front grip − front regen)/bias, (rear grip − rear regen)/(1 − bias)) + regen. With ABS the ideal limit is kept. Before, the driver planned for both axles at the limit whatever the bias, so without ABS it braked too late: lock-ups and off-track excursions. | `computeGGV` |
| 2 | **"Riferimento QSS" covers only the timed section.** Acceleration uses the start-to-finish line, skidpad the average of the two timed laps. It used to include the run-off to a stop: 57.7 s for a 3.8 s acceleration run. | `speedProfile` |
| 3 | **Acceleration rollout.** The car is staged 0.30 m behind the start line (FS rules) and timing starts when it crosses the line. Times are ≈ 0.2 s shorter than before and comparable with official results. | `buildTrack`, `Simulation` |
| 4 | **Rear-wheel drive** (`Trazione` = `Posteriore`). The front motors give no torque and no regen and draw no electrical power. They still spin with the wheels, so their inertia is kept. Torque split, torque vectoring (rear axle only) and the power limit use only the driven wheels. | `prepare`, `computeGGV`, `Simulation` |
| 5 | **`r_roll`**: measured effective rolling radius (0 = from the tyre file). FE-02: 0.231 m. | `prepare` |
| 6 | Rolling-resistance limit raised to 0.12, so the drag measured in coast-downs can be entered. | schema |
| 7 | The unsprung masses' lateral force is counted once (sprung part at the roll centre), as in the quasi-static model. | `Simulation` |
| 8 | The standing-start first lap uses the same driver margin as the other laps. | `speedProfile` |
| 9 | Menu **⋯ → 🏎️ Setup FE-02** loads the setup below, including the test track. | UI |

With the default 4WD car the results are unchanged, apart from points 2–3 and 7–8:

| Event | Before | After |
|---|---|---|
| Autocross | 34.184 s | 34.192 s |
| Skidpad | 4.460 s | 4.457 s |
| Acceleration | 3.830 s | 3.601 s (rollout) |

## FE-02 setup (`FE02_setup.json`, also in the menu)

| Parameter | Value | Source |
|---|---|---|
| Mass | 300.9 kg car (accumulator included) + 79.4 kg driver = 380.3 kg | team, 15/11/2026 |
| Drive | RWD (INV3/INV4) | logs 08/11 and 14/11 |
| Motor torque | 10.9 Nm per motor | measured (`fe02can/vehicle.py`, 100 % of the limit); VCU 14/11 `STC_MAX_TORQUE_PER_MOTOR_NM 10` |
| Max motor speed | 18 600 rpm | VCU `Max_Spd` |
| Power limit | 40 kW | VCU 14/11 `STC_POWER_LIMIT_W 40000` |
| Gear / rolling radius | 14.5 / 231 mm | team / fitted on GPS vs front wheel speed |
| Drag | crr 0.082, CdA 0.27 m², ClA 0 | coast-down 14/11: 307 N + 0.157·v² (REPORT 4.8). crr includes mechanical drag. CdA is poorly resolved at 10–40 km/h. |
| Pack | 144s × 4p, 4.0 Ah, R0 12 + R1 4 mΩ per cell (0.576 Ω pack) | 144s from V_pack / V_cell. **4 × 4 Ah = 16 Ah is an estimate** (charge drawn vs rest voltage: 14–19 Ah). R from the pack fit 0.52–0.62 Ω. |
| LV auxiliaries on HV | 0 W | LV runs from its own 8S12P battery |
| Regen, TV, TC/ABS | off | VCU (negative torque limit always 0) |
| Track | `FE02_track_Ferrara_2026-11-08_run20_lap12.csv`, 358 m, endurance 4 laps, line = the driven line | GoPro GPS GH010117, 08/11 run 20 lap 12 (32.83 s) |
| Ambient / start temperatures | 12 / 20 °C | November test days |

**To confirm (placeholders):**
* **Geometry:** wheelbase 1700 mm, front weight share 47 %, CG height 250 mm, tracks 1200 mm. These are taken from the VCU torque-vectoring constants (`FSC_Torque_Vectoring.h`). The same file has `r_wheel = 0.3` and `G = 16.16`, which don't match the real 0.231 m and 14.5, so these values are unverified.
* **Brake bias:** 65 % front (simulator default). Not measured.
* **Tyres:** default FSAE 10" tyre with `mu_scale` 1. Load the Pirelli 185/40-13 `.tir` if available.
* **Suspension, cooling, cell mass:** simulator defaults.

## Validation against the real car (08/11 run 20, best lap 32.83 s)

* **Straights and powertrain match.**
  * Peak acceleration: simulated 0.32 g, measured 0.30 g.
  * Both gain the same speed on the main straight: ≈ +45 km/h over 90 m.
  * The mass, motor torque, power and drag calibration is therefore consistent.
* **Corners and braking don't match.**
  * The simulated driver laps in 26.1 s at the tyre limit (1.5 g lateral, −1.0 g braking, hairpins at 26–36 km/h). Even with 30 % less grip (`mu_scale` 0.7) it laps in 29.0 s.
  * The real driver took the hairpins at 15–25 km/h and braked at most −0.57 g.
  * The difference is the driver's margin and the rear brakes: on 08/11 the rears locked from ≈ 0.3–0.5 g.
  * For a like-for-like comparison, lower `Sfruttamento del limite` (driver) or `mu_scale` until the corner speeds match, then use the model to test changes (bias, torque, power).
* **The pack is above the FS limit at full charge.** 144s × 4.2 V = 605 V, over the 600 V limit (the simulator warns about this). Check the maximum charge voltage / cell count.

## Known limitations (unchanged)

* **Spins under braking with ABS on and regen off.** At the turn-in of the autocross track, both axles held at peak brake slip leave no lateral grip at the rear. The original code does the same.
* **The driver model brakes at the tyre limit**, not at a human margin.
* Quasi-static braking with regen assumes regen is split evenly between the driven axles.
