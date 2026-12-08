#!/usr/bin/env bash
set -Eeuo pipefail

: "${CRISPASR_API_KEYS:?CRISPASR_API_KEYS is required}"
: "${ASR_API_KEY:?ASR_API_KEY is required}"

ASR_PID=""
UI_PID=""

cleanup() {
  trap - TERM INT
  if [[ -n "$UI_PID" ]] && kill -0 "$UI_PID" 2>/dev/null; then
    kill -TERM "$UI_PID" 2>/dev/null || true
  fi
  if [[ -n "$ASR_PID" ]] && kill -0 "$ASR_PID" 2>/dev/null; then
    kill -TERM "$ASR_PID" 2>/dev/null || true
  fi
  wait || true
}

trap 'cleanup; exit 143' TERM INT

cd /opt/crispasr
/opt/crispasr/crispasr \
  --server \
  --host 0.0.0.0 \
  --port 8080 \
  --backend cohere_v2 \
  -m /models/nano-q4.gguf \
  -t 4 \
  -ck 35 \
  --vad \
  -vm /models/ggml-silero-v6.3.0.bin &
ASR_PID=$!

ready=0
for _ in {1..90}; do
  if ! kill -0 "$ASR_PID" 2>/dev/null; then
    wait "$ASR_PID" || status=$?
    echo "ASR engine exited before becoming ready" >&2
    exit "${status:-1}"
  fi
  if curl -fsS --max-time 2 http://127.0.0.1:8080/health >/dev/null 2>&1; then
    ready=1
    break
  fi
  sleep 1
done
if [[ "$ready" -ne 1 ]]; then
  echo "ASR engine health check timed out" >&2
  cleanup
  exit 1
fi

cd /opt/stt
env -u CRISPASR_API_KEYS \
  ASR_URL=http://127.0.0.1:8080 \
  MAX_UPLOAD_MB="${MAX_UPLOAD_MB:-70}" \
  MAX_AUDIO_SECONDS="${MAX_AUDIO_SECONDS:-600}" \
  GLOBAL_REQUESTS_PER_HOUR="${GLOBAL_REQUESTS_PER_HOUR:-60}" \
  /opt/stt/asr-ui &
UI_PID=$!

set +e
wait -n "$ASR_PID" "$UI_PID"
status=$?
set -e
echo "a supervised process exited with status $status; stopping the container" >&2
cleanup
exit "$status"
