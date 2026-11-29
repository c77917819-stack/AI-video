#!/usr/bin/env bash
# Start Unsloth Studio (LTX) on :8888 and ensure LTX-2.5 GGUF is loaded.
set -euo pipefail
STUDIO="${UNSLOTH_STUDIO_HOME:-/mnt/models-extra/ltx/unsloth-studio}"
export UNSLOTH_STUDIO_HOME="$STUDIO"
export HF_HOME="${HF_HOME:-/mnt/models-extra/ltx/hf-cache}"
export HF_ENDPOINT="${HF_ENDPOINT:-https://hf-mirror.com}"
UNSLOTH_BIN="$STUDIO/bin/unsloth"
KEY_FILE="${AI_VIDEO_LTX_UNSLOTH_KEY:-$STUDIO/panel.api_key}"
MODEL="${AI_VIDEO_LTX_UNSLOTH_MODEL:-/mnt/models-extra/ltx-2.5/distilled}"
COMPANIONS="${AI_VIDEO_LTX_COMPANIONS:-/mnt/models-extra/ltx/companions}"
LOG="${UNSLOTH_STUDIO_LOG:-/mnt/models-extra/ltx/unsloth-studio.log}"
PORT="${UNSLOTH_STUDIO_PORT:-8888}"

if [[ ! -x "$UNSLOTH_BIN" ]]; then
  echo "missing unsloth binary: $UNSLOTH_BIN" >&2
  exit 1
fi

if ! curl -fsS "http://127.0.0.1:${PORT}/api/health" >/dev/null 2>&1; then
  # python urllib fallback if curl absent
  if ! python3 - <<PY >/dev/null 2>&1
import urllib.request
urllib.request.urlopen('http://127.0.0.1:${PORT}/api/health', timeout=2)
PY
  then
    pkill -f "unsloth studio" 2>/dev/null || true
    sleep 1
    nohup "$UNSLOTH_BIN" studio -H 127.0.0.1 -p "$PORT" >"$LOG" 2>&1 &
    echo $! > /tmp/unsloth-studio.pid
    echo "started unsloth pid=$(cat /tmp/unsloth-studio.pid)"
  fi
fi

python3 - <<PY
import json, time, urllib.request
from pathlib import Path
base="http://127.0.0.1:${PORT}"
key=Path("${KEY_FILE}").read_text().strip()
headers={"Authorization":f"Bearer {key}","Content-Type":"application/json"}
for i in range(60):
  try:
    urllib.request.urlopen(urllib.request.Request(base+"/api/health", headers=headers), timeout=3)
    break
  except Exception:
    time.sleep(1)
else:
  raise SystemExit("unsloth health timeout")

st=json.loads(urllib.request.urlopen(urllib.request.Request(base+"/api/inference/video/status", headers=headers), timeout=30).read())
if st.get("loaded"):
  print("video model already loaded", st.get("family"))
  raise SystemExit(0)
model=Path("${MODEL}")
gguf=next(iter(sorted(model.glob("*.gguf"))), None) if model.is_dir() else None
body={
  "model_path": str(model),
  "model_kind": "gguf",
  "family_override": "ltx-2.5",
  "base_repo": "${COMPANIONS}",
  "memory_mode": "balanced",
}
if gguf:
  body["gguf_filename"]=gguf.name
req=urllib.request.Request(base+"/api/inference/video/load", data=json.dumps(body).encode(), headers=headers, method="POST")
with urllib.request.urlopen(req, timeout=600) as r:
  r.read()
for i in range(90):
  st=json.loads(urllib.request.urlopen(urllib.request.Request(base+"/api/inference/video/status", headers=headers), timeout=60).read())
  if st.get("loaded"):
    print("video model loaded", st.get("family"))
    raise SystemExit(0)
  time.sleep(2)
raise SystemExit("video model load timeout")
PY
