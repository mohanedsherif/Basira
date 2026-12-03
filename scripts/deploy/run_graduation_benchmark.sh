#!/usr/bin/env bash
# BASIRA graduation benchmark: YOLO11n vs YOLO11s vs YOLO11n + EXPERIMENTAL hazard specialist,
# measured ON the Raspberry Pi 5. Claude cannot reach the Pi, so you run this and copy the
# output folder back to benchmarks/results/pi5_graduation/ on the PC.
#
#   sudo systemctl stop basira            # free the camera and the CPU
#   bash scripts/deploy/run_graduation_benchmark.sh
#   sudo systemctl start basira
#
# Safety: installs and upgrades NOTHING (no apt, no pip). It only reads the deployed model,
# backs it up first, and writes new exports into models/exported/<candidate>/. The deployed
# YOLO11n and the service configuration are left exactly as they are.
#
# Needs (copy from the PC first, see docs/graduation_report.md §Rollback and Pi steps):
#   ~/basira/models/yolo11s.pt                              YOLO11s weights
#   ~/basira/models/hazard/hazard_yolo11n_416.pt           the trained specialist
#   ~/basira/models/hazard/hazard_classes.json             its held-out gate
#   ~/basira/eval/basira_hazard/{test,manifest.json,coco_overlap_test.json}   (optional, for accuracy)
# Missing pieces are skipped and reported, never faked.
set -uo pipefail

BASE="$HOME/basira"
cd "$BASE/app" || exit 1
PY="$BASE/venv/bin/python"
EDITION=$(cat "$BASE/edition" 2>/dev/null || echo core)
export BASIRA_PROFILE="basira-$EDITION" BASIRA_RUNTIME_DIR="$BASE/data" BASIRA_MODELS_DIR="$BASE/models" \
       BASIRA_ENV_FILE="$BASE/.env" PYTHONPATH="$BASE/app/src"
STAMP=$(date +%Y%m%d_%H%M)
OUT=${OUT:-$BASE/data/validation/graduation_$STAMP}
THREADS=${THREADS:-3}
FRAMES=${FRAMES:-600}
SOAK_MINUTES=${SOAK_MINUTES:-30}
M=$BASE/models
N11=$M/exported/yolo11n/yolo11n_416_ncnn_model
S11=$M/exported/yolo11s/yolo11s_416_ncnn_model
HZ=$M/exported/hazard/hazard_yolo11n_416_ncnn_model
IMAGES=$BASE/eval/coco/images/val2017
EVAL_LIST=$BASE/eval/coco/val_subset.txt
mkdir -p "$OUT"
exec > >(tee -a "$OUT/run.log") 2>&1
STATUS=()

if systemctl is-active --quiet basira 2>/dev/null; then
  echo "The basira service is running. Stop it first: sudo systemctl stop basira"; exit 1
fi

echo "== 0. Backup of the deployed model (rollback source)"
BACKUP=$BASE/backups/models_$STAMP
mkdir -p "$BACKUP"
cp -a "$M/exported/yolo11n" "$BACKUP/" && sha256sum "$N11"/* > "$BACKUP/yolo11n_416.sha256"
echo "   backup: $BACKUP"

echo "== 1. Environment"
"$PY" scripts/deploy/inspect_raspberry_pi.py --out "$OUT/environment.json" || STATUS+=("WARN environment probe failed")
vcgencmd get_throttled > "$OUT/throttled_before.txt" 2>&1 || true

export_ncnn () {   # $1 weights, $2 target dir name, $3 destination folder
  local weights=$1 dest=$3/$2
  if [ -d "$dest" ]; then echo "   present: $dest"; return 0; fi
  if [ ! -f "$weights" ]; then echo "   SKIP: $weights not copied to the Pi"; return 1; fi
  local tmp; tmp=$(mktemp -d)
  cp "$weights" "$tmp/"
  ( cd "$tmp" && "$PY" -c "from ultralytics import YOLO; YOLO('$(basename "$weights")').export(format='ncnn', imgsz=416)" ) \
     > "$OUT/export_$2.log" 2>&1 || { echo "   FAILED export of $weights (see export_$2.log)"; rm -rf "$tmp"; return 1; }
  mkdir -p "$3" && mv "$tmp/$(basename "${weights%.pt}")_ncnn_model" "$dest" && rm -rf "$tmp"
  echo "   exported: $dest"
}

echo "== 2. NCNN exports of the candidates (on the Pi; Windows blocks the converter)"
export_ncnn "$M/yolo11s.pt" yolo11s_416_ncnn_model "$M/exported/yolo11s" || STATUS+=("SKIP YOLO11s export")
export_ncnn "$M/hazard/hazard_yolo11n_416.pt" hazard_yolo11n_416_ncnn_model "$M/exported/hazard" || STATUS+=("SKIP hazard export")
[ -f "$M/hazard/hazard_classes.json" ] && cp "$M/hazard/hazard_classes.json" "$OUT/"

MODELS="$N11"; [ -d "$S11" ] && MODELS="$MODELS $S11"; [ -d "$HZ" ] && MODELS="$MODELS $HZ"
[ -d "$IMAGES" ] || IMAGES=$("$PY" -c 'from ultralytics.utils import ASSETS; print(ASSETS)')

echo "== 3. Model-only speed, $THREADS threads (latency p50/p95, RSS, CPU, temperature)"
# shellcheck disable=SC2086
"$PY" scripts/benchmarks/benchmark_models.py --models $MODELS --threads "$THREADS" --images "$IMAGES" \
    --warmup 20 --runs 300 --repeats 3 --cooldown 20 --out "$OUT/model_speed" || STATUS+=("FAIL model speed")

echo "== 4. Whole detector pipeline per frame (tracking, alerts, specialist every 2nd frame)"
CONFIGS=(--config "yolo11n_416=$N11")
[ -d "$S11" ] && CONFIGS+=(--config "yolo11s_416=$S11")
[ -d "$HZ" ] && CONFIGS+=(--config "yolo11n_416+hazard=$N11,$HZ")
"$PY" scripts/benchmarks/benchmark_pipeline.py "${CONFIGS[@]}" --images "$IMAGES" --threads "$THREADS" \
    --frames "$FRAMES" --out "$OUT/pipeline" || STATUS+=("FAIL pipeline benchmark")
# Same at the live rate (0.132 s per frame): CPU and temperature as in real use.
"$PY" scripts/benchmarks/benchmark_pipeline.py "${CONFIGS[@]}" --images "$IMAGES" --threads "$THREADS" \
    --frames 900 --pace 0.132 --out "$OUT/pipeline_live_rate" || STATUS+=("FAIL paced pipeline benchmark")

echo "== 5. Accuracy ON THE PI, identical images to the PC run (NCNN, squash, conf 0.40)"
if [ -f "$EVAL_LIST" ]; then
  ACC_MODELS="$N11"; [ -d "$S11" ] && ACC_MODELS="$ACC_MODELS $S11"
  # shellcheck disable=SC2086
  "$PY" scripts/evaluation/evaluate_accuracy.py --models $ACC_MODELS --imgsz 416 --preprocess squash \
      --conditions clean low_light motion_blur --list "$EVAL_LIST" --out "$OUT/accuracy_coco" || STATUS+=("FAIL COCO accuracy")
else
  STATUS+=("SKIP COCO accuracy: $EVAL_LIST missing (deploy_pi.sh --with-eval-data)")
fi
if [ -d "$HZ" ] && [ -f "$BASE/eval/basira_hazard/manifest.json" ]; then
  "$PY" scripts/models/evaluate_hazard.py --model "$HZ" --data "$BASE/eval/basira_hazard" --device cpu \
      --coco-models "$N11" $( [ -d "$S11" ] && echo "$S11" ) --out "$OUT/accuracy_hazard" || STATUS+=("FAIL hazard accuracy")
else
  STATUS+=("SKIP hazard accuracy on the Pi: copy datasets/basira_hazard (test split) to $BASE/eval/basira_hazard")
fi

echo "== 6. Speech: alert raised -> audio starts (synthesis and queueing; not the Bluetooth delay)"
"$PY" scripts/benchmarks/benchmark_voice.py --out "$OUT/voice" || STATUS+=("FAIL voice benchmark")

echo "== 7. Real CSI camera -> detection soak, ${SOAK_MINUTES} min, default model"
"$PY" scripts/benchmarks/benchmark_stream.py --camera --model "$N11" --threads "$THREADS" \
    --minutes "$SOAK_MINUTES" --out "$OUT/csi_soak" || STATUS+=("FAIL camera soak")
vcgencmd get_throttled > "$OUT/throttled_after.txt" 2>&1 || true

echo "== 8. Deployed model unchanged?"
if sha256sum -c "$BACKUP/yolo11n_416.sha256" > "$OUT/deployed_model_check.txt" 2>&1; then
  echo "   yes (sha256 matches the backup)"
else
  STATUS+=("FAIL the deployed model changed during the run; restore from $BACKUP")
fi

echo
echo "== Summary"
for s in "${STATUS[@]}"; do echo "   $s"; done
[ ${#STATUS[@]} -eq 0 ] && echo "   every step ran"
echo "Results: $OUT"
echo "Copy back:  scp -r $(whoami)@$(hostname -I | awk '{print $1}'):$OUT benchmarks/results/pi5_graduation/"
