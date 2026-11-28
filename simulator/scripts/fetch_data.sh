#!/usr/bin/env bash
# Extract every log archive stored in the repository branches into ./data
#   data/vehicle/<session>/...   on-car socketcan logger (listen-only)      - zips on main or can-logs-vehicle
#   data/pit/<session>/...       pit-side telemetry receiver                - zips on main
#   data/codes/<project>/...     firmware that produced the frames          - branch firmware
#   data/temps/*.picolog         PicoLog TC-08 thermocouple captures        - branch picolog-temperatures
#   data/lvbms/**/<id>_run/      LV battery BMS serial logs                 - branch lv-bms-logs
#
# CAN archives (.zip or .7z; .7z needs `pip install py7zr`) may sit on either log branch and may contain one session folder, several, or a
# logs/ folder: every folder holding a session.json is a session, and it is filed as vehicle-
# or pit-side from its own metadata ("backend": "socketcan" = on-car logger, "source":
# "telemetry" = pit receiver), not from the zip name or branch.
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
BRANCHES="main can-logs-vehicle firmware picolog-temperatures lv-bms-logs gopro-telemetry"
git fetch -q origin $BRANCHES || true
rm -rf data && mkdir -p data/vehicle data/pit data/codes data/temps data/lvbms data/gopro data/.zips data/.x

has_branch() { git rev-parse -q --verify "origin/$1" >/dev/null; }

# --- CAN sessions (main + can-logs-vehicle)
for br in main can-logs-vehicle; do
  has_branch "$br" || continue
  git ls-tree --name-only "origin/$br" | grep -iE '\.(zip|7z)$' | while read -r z; do
    tmp="data/.zips/$(echo "$br-$z" | tr ' /' '__')"
    git show "origin/$br:$z" > "$tmp"
    case "${z,,}" in
      *.7z) python3 -c "import py7zr,sys; py7zr.SevenZipFile(sys.argv[1]).extractall(sys.argv[2])" "$tmp" data/.x ;;
      *)    unzip -oq "$tmp" -d data/.x ;;
    esac
  done
done
python3 - <<'EOF'
import json, shutil
from pathlib import Path
x = Path("data/.x")
for sj in sorted(x.rglob("session.json")):
    d = sj.parent
    meta = json.loads(sj.read_text())
    side = "pit" if meta.get("source") == "telemetry" else "vehicle"
    dest = Path("data") / side / d.name
    if dest.exists():                       # same session stored twice (e.g. on two branches)
        continue
    shutil.move(str(d), dest)
for lb in x.rglob("loopback_*.json"):       # logger self-tests
    shutil.move(str(lb), Path("data/vehicle") / lb.name)
EOF

# --- GoPro telemetry exported to JSON (branch gopro-telemetry): <clip>_telemetry.json / <clip>_gps_data.json,
#     loose or inside zips. GPS-only exports are also kept in the repo under gopro/.
if has_branch gopro-telemetry; then
  git ls-tree -r --name-only origin/gopro-telemetry | grep -iE '(_(telemetry|gps_data)\.json|\.gpx)$' | while read -r f; do
    git show "origin/gopro-telemetry:$f" > "data/gopro/$(basename "$f")"
  done
fi

# --- PicoLog TC-08 captures (.picolog, also uploaded as .picolog.tar)
if has_branch picolog-temperatures; then
  git ls-tree --name-only origin/picolog-temperatures | grep -iE '\.picolog(\.tar)?$' | while read -r f; do
    out="${f%.tar}"; out="${out%.TAR}"
    git show "origin/picolog-temperatures:$f" > "data/temps/$out"
  done
fi

# --- LV battery BMS serial logs (branch lv-bms-logs): zips of <date>/<YYYYMMDDTHHMMSSZ>_run/ folders
if has_branch lv-bms-logs; then
  git ls-tree --name-only origin/lv-bms-logs | grep -iE '\.zip$' | while read -r z; do
    tmp="data/.zips/lvbms-$(echo "$z" | tr ' /' '__')"
    git show "origin/lv-bms-logs:$z" > "$tmp"
    unzip -oq "$tmp" -d data/lvbms
  done
fi

# --- firmware sources
git ls-tree --name-only origin/firmware | grep '\.zip$' | while read -r z; do
  tmp="data/.zips/codes-$(echo "$z" | tr ' /' '__')"
  git show "origin/firmware:$z" > "$tmp"
  unzip -oq "$tmp" -d "data/codes/${z%.zip}"
done
rm -rf data/.zips data/.x
echo "Sessions:"; ls data/vehicle data/pit data/temps; find data/lvbms -maxdepth 2 -name "*_run"
