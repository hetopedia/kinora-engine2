#!/usr/bin/env bash
# Kinora compose worker: claim a job, build the video on this runner, upload it, report back.
# Runs on GitHub Actions (standard runner, public repo = free minutes).
set -uo pipefail

API="${API:-https://hetostudio.pages.dev}"
KEY="${RELAY_KEY:?RELAY_KEY missing}"
GH_TOKEN="${GH_TOKEN:?GH_TOKEN missing}"
REPO="${REPO:-hetohq/hetostudio}"
BUDGET="${BUDGET_SECONDS:-1500}"          # stop claiming new jobs after this
JOB_LIMIT="${JOB_LIMIT:-3}"               # jobs per run
ENGINE="$(cd "$(dirname "$0")/.." && pwd)/engine"
START=$(date +%s)
DONE=0

api() { curl -sS -H "x-relay-key: $KEY" -H 'content-type: application/json' "$@"; }

upload_video() {  # $1 file, $2 job id -> prints "ok" on success
  local file="$1" id="$2" resp
  resp=$(curl -sS -X POST "$API/api/internal/video?key=$id" \
    -H "x-relay-key: $KEY" -H 'content-type: video/mp4' \
    --data-binary "@$file")
  printf '%s' "$resp" | grep -q '"ok":true' && printf 'ok'
}

while :; do
  NOW=$(date +%s)
  [ $((NOW - START)) -gt "$BUDGET" ] && { echo "budget reached"; break; }
  [ "$DONE" -ge "$JOB_LIMIT" ] && { echo "job limit reached"; break; }

  CLAIM=$(api -X POST "$API/api/internal/claim" -d '{}')
  ID=$(printf '%s' "$CLAIM" | jq -r '.job.id // empty')
  [ -z "$ID" ] && { echo "queue empty"; break; }

  PROMPT=$(printf '%s' "$CLAIM" | jq -r '.job.prompt')
  VOICE=$(printf '%s' "$CLAIM" | jq -r '.job.voice // "male"')
  RECKEY=$(printf '%s' "$CLAIM" | jq -r '.job.recordingKey // empty')
  echo "job $ID voice=$VOICE prompt=$PROMPT"

  WORK="/tmp/kinora/$ID"
  rm -rf "$WORK"; mkdir -p "$WORK"

  CAPS=$(printf '%s' "$CLAIM" | jq -r 'if (.job.captions // false) then "1" else "0" end')
  SECS=$(printf '%s' "$CLAIM" | jq -r '.job.seconds // 30')
  QUAL=$(printf '%s' "$CLAIM" | jq -r '.job.quality // "720p"')
  ARGS=(prepare "$PROMPT" --voice "$VOICE" --seconds "$SECS" --quality "$QUAL")
  [ "$CAPS" = "1" ] && ARGS+=(--captions)
  if [ "$VOICE" = "recording" ]; then
    if [ -z "$RECKEY" ]; then
      api -X POST "$API/api/internal/result" -d "$(jq -nc --arg id "$ID" '{id:$id,status:"failed",error:"recording_missing"}')" >/dev/null
      continue
    fi
    curl -sS -H "x-relay-key: $KEY" "$API/api/internal/recording?key=$RECKEY" -o "$WORK/recording.bin"
    # keep only the audio stream, whatever container the browser produced
    ffmpeg -y -loglevel error -i "$WORK/recording.bin" -vn -ac 1 -ar 24000 "$WORK/recording.wav" || {
      api -X POST "$API/api/internal/result" -d "$(jq -nc --arg id "$ID" '{id:$id,status:"failed",error:"recording_unreadable"}')" >/dev/null
      continue; }
    ARGS+=(--recording "$WORK/recording.wav")
  fi

  OUT=$(cd "$ENGINE" && KINORA_TTS_DIR="${KINORA_TTS_DIR:-/tmp/tts/kinora-egyptian-tts}" python3 compose.py "${ARGS[@]}" 2>&1)
  echo "$OUT" | tail -20
  DIR=$(printf '%s' "$OUT" | sed -n 's/^DIR //p' | tail -1)
  if [ -z "$DIR" ]; then
    api -X POST "$API/api/internal/result" -d "$(jq -nc --arg id "$ID" '{id:$id,status:"failed",error:"prepare_failed"}')" >/dev/null
    DONE=$((DONE+1)); continue
  fi

  ( cd "$ENGINE" && KINORA_TTS_DIR="${KINORA_TTS_DIR:-/tmp/tts/kinora-egyptian-tts}" python3 compose.py clips "$DIR" ) || true
  ( cd "$ENGINE" && KINORA_TTS_DIR="${KINORA_TTS_DIR:-/tmp/tts/kinora-egyptian-tts}" python3 compose.py finish "$DIR" ) || {
    api -X POST "$API/api/internal/result" -d "$(jq -nc --arg id "$ID" '{id:$id,status:"failed",error:"render_failed"}')" >/dev/null
    DONE=$((DONE+1)); continue; }

  MP4="$DIR/video.mp4"
  if [ ! -s "$MP4" ]; then
    api -X POST "$API/api/internal/result" -d "$(jq -nc --arg id "$ID" '{id:$id,status:"failed",error:"no_output"}')" >/dev/null
    DONE=$((DONE+1)); continue
  fi

  UP=$(upload_video "$MP4" "$ID")
  if [ "$UP" != "ok" ]; then
    api -X POST "$API/api/internal/result" -d "$(jq -nc --arg id "$ID" '{id:$id,status:"failed",error:"upload_failed"}')" >/dev/null
    DONE=$((DONE+1)); continue
  fi

  api -X POST "$API/api/internal/result" -d "$(jq -nc --arg id "$ID" '{id:$id,status:"done",url:"d1",videoId:"d1"}')" >/dev/null
  echo "done $ID"
  DONE=$((DONE+1))
done

echo "worker finished, jobs done: $DONE"
