#!/usr/bin/env bash
# Start local Ollama for the novel writing desk (CUDA V100).
set -euo pipefail
export PATH="$HOME/.local/bin:$PATH"
export LD_LIBRARY_PATH="$HOME/.local/lib/ollama/cuda_v12:$HOME/.local/lib/ollama:${LD_LIBRARY_PATH:-}"
export OLLAMA_HOST="${OLLAMA_HOST:-127.0.0.1:11434}"

_llm_up() {
  # Accept either native Ollama (/api/tags) or an OpenAI-compatible
  # llama-server (/v1/models) already listening on the same port.
  curl -fsS "http://127.0.0.1:11434/api/tags" >/dev/null 2>&1 \
    || curl -fsS "http://127.0.0.1:11434/v1/models" >/dev/null 2>&1
}

if _llm_up; then
  echo "LLM service already running on $OLLAMA_HOST (ollama or llama-server)"
  if [ -x "$HOME/.local/bin/ollama" ]; then
    ~/.local/bin/ollama list || true
  else
    curl -fsS "http://127.0.0.1:11434/v1/models" | head -c 400 || true
    echo
  fi
  exit 0
fi

nohup ~/.local/bin/ollama serve > /tmp/ollama-serve.log 2>&1 &
echo $! > /tmp/ollama-serve.pid
for i in $(seq 1 30); do
  if curl -fsS "http://127.0.0.1:11434/api/tags" >/dev/null 2>&1; then
    echo "Ollama ready on $OLLAMA_HOST (pid $(cat /tmp/ollama-serve.pid))"
    ~/.local/bin/ollama list
    exit 0
  fi
  sleep 1
done
echo "Ollama failed to start; see /tmp/ollama-serve.log" >&2
exit 1
