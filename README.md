# FE-02-Simulator-

The team's **FSAE EV lap simulator** (Ferrara Squadra Corse), set up for the FE-02 with the data
from the November 2026 test days, together with the analysis code and raw logs it was tuned on.

## Open the simulator

Download `simulator/simulator/FSAE_EV_Simulator.html` and open it in a browser. Nothing to install.
The default preset is **FE-02 · configurazione dei test di nov. 2026**; every parameter shows where
its value comes from.

## What's in this repository

| Path | What it is |
|---|---|
| `simulator/simulator/` | The simulator (`FSAE_EV_Simulator.html`), the FE-02 setup (`FE02_setup.json`), a measured lap and the GPS test track of 8 Nov 2026 (run 20, lap 12), and a README with the physics fixes and every parameter changed from the test data. |
| `simulator/` (rest) | A copy of the analysis code from [FE-02-Data-Analysis](https://github.com/Zompire185/FE-02-Data-Analysis): the `fe02can` decoder, DBC, scripts, `REPORT.md`, reports and the telemetry page. |
| `simulator/raw-logs/` | One copy of every raw log from the FE-02-Data-Analysis data branches, in a folder per branch. |

## Branches

There is one branch, which is also the default branch. All the work above is on it.

## Working on this repository with Claude

[`CLAUDE.md`](CLAUDE.md) holds the rules Claude Code follows here: descriptive branch names, and the
README updated after every piece of work.
