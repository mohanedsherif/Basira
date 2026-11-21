#!/usr/bin/env bash
# BASIRA hardware validation. Run ON the Raspberry Pi after verify_pi.sh passes. Stop the
# service first, so the two do not fight over the camera: sudo systemctl stop basira
#
#   bash scripts/deploy/run_pi_validation.sh                   # about 1 hour
#   SOAK_MINUTES=60 bash scripts/deploy/run_pi_validation.sh
#
# Results land in ~/basira/data/validation/<pi-model>_<date>/. Copy that folder back and put
# the numbers in docs/performance_report.md.
set -euo pipefail

BASE="$HOME/basira"
cd "$BASE/app"
PY="$BASE/venv/bin/python"
EDITION=$(cat "$BASE/edition" 2>/dev/null || echo core)
export BASIRA_PROFILE="basira-$EDITION" BASIRA_RUNTIME_DIR="$BASE/data" BASIRA_MODELS_DIR="$BASE/models" \
       BASIRA_ENV_FILE="$BASE/.env" PYTHONPATH="$BASE/app/src"
MODEL_DIR=$BASE/models/exported/yolo11n
TAG=$(tr -d '\0' </proc/device-tree/model 2>/dev/null | tr ' ' '_' | tr -cd '[:alnum:]_' || echo unknown)
OUT=${OUT:-$BASE/data/validation/${TAG}_$(date +%Y%m%d_%H%M)}
EVAL_LIST=$BASE/eval/coco/val_subset.txt
SOAK_MINUTES=${SOAK_MINUTES:-30}
THREADS=${THREADS:-"2 3 4"}
BEST=${BEST:-$MODEL_DIR/yolo11n_416_ncnn_model}
mkdir -p "$OUT"

echo "== 1. Environment"
"$PY" scripts/deploy/inspect_raspberry_pi.py --out "$OUT/environment.json"

echo "== 2. Test suite on the device, including hardware tests"
# Keep going after test failures (the measurements below are still worth having), but remember
# them: the run must not end with exit status 0 when tests failed.
PYTEST_STATUS=0
"$PY" -m pytest tests -q -p no:cacheprovider 2>&1 | tee "$OUT/pytest.txt" || PYTEST_STATUS=$?

echo "== 3. Inference speed: input size x threads"
MODELS=""
for f in "$MODEL_DIR/yolo11n_224_ncnn_model" "$MODEL_DIR/yolo11n_320_ncnn_model" "$MODEL_DIR/yolo11n_416_ncnn_model"; do
  [ -e "$f" ] && MODELS="$MODELS $f" || echo "   (missing, skipped: $f)"
done
IMAGES=$BASE/eval/coco/images/val2017
[ -d "$IMAGES" ] || IMAGES=$("$PY" -c 'from ultralytics.utils import ASSETS; print(ASSETS)')
# shellcheck disable=SC2086
"$PY" scripts/benchmarks/benchmark_models.py --models $MODELS --threads $THREADS --images "$IMAGES" \
    --warmup 20 --runs 200 --repeats 3 --cooldown 20 --out "$OUT/speed"

echo "== 4. Accuracy on the same images as the Windows run"
if [ -f "$EVAL_LIST" ]; then
  "$PY" scripts/evaluation/evaluate_accuracy.py --models "$BEST" --imgsz 416 --preprocess squash \
      --conditions clean --list "$EVAL_LIST" --out "$OUT/accuracy"
else
  echo "   Skipped: run deploy_pi.sh with --with-eval-data first."
fi

echo "== 5. Real CSI camera to detection, ${SOAK_MINUTES} minutes (thermal, memory, stability)"
"$PY" scripts/benchmarks/benchmark_stream.py --camera --model "$BEST" --threads 3 \
    --minutes "$SOAK_MINUTES" --out "$OUT/csi_soak"

# Diagnostic only: a missing vcgencmd must not fail the run.
vcgencmd get_throttled | tee "$OUT/throttled_after.txt" || true

echo
echo "== Summary"
if [ "$PYTEST_STATUS" -eq 0 ]; then
  echo "PASS  test suite"
else
  echo "FAIL  test suite (pytest exit status $PYTEST_STATUS, see $OUT/pytest.txt)"
fi
echo "PASS  measurement steps 3-5 ran (read the numbers; they have no pass mark here)"
echo "Results: $OUT"
[ "$PYTEST_STATUS" -eq 0 ]
