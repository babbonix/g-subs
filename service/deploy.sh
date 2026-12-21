#!/usr/bin/env bash
# Ship the transcription service to the mini PC and restart it.
#   service/deploy.sh            # code + rebuild + health check
#   service/deploy.sh --models   # also copy the whisper.cpp models from ~/g-subs-bench on the box
set -euo pipefail
HOST=${GSUBS_HOST:-homelab}
REMOTE=${GSUBS_HOME:-/home/davide/g-subs}
ROOT=$(cd "$(dirname "$0")/.." && pwd)

ssh "$HOST" "mkdir -p $REMOTE/src $REMOTE/data $REMOTE/models"
rsync -az --delete --exclude __pycache__ --exclude '*.pyc' \
  "$ROOT/gsubs" "$ROOT/service" "$HOST:$REMOTE/src/"

if [[ "${1:-}" == "--models" ]]; then
  ssh "$HOST" "cd $REMOTE/models && for m in large-v3-q5_0 large-v3-turbo-q8_0; do
    [ -s ggml-\$m.bin ] || cp ~/g-subs-bench/models/ggml-\$m.bin . 2>/dev/null \
      || curl -fsSL -o ggml-\$m.bin https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-\$m.bin; done; ls -la"
fi

ssh "$HOST" "test -f $REMOTE/.env" || { echo "Missing $REMOTE/.env on $HOST: copy service/.env.example there (chmod 600)."; exit 1; }
ssh "$HOST" "cd $REMOTE && RENDER_GID=\$(getent group render | cut -d: -f3) VIDEO_GID=\$(getent group video | cut -d: -f3) \
  GSUBS_UID=\$(id -u) GSUBS_GID=\$(id -g) docker compose -f src/service/compose.yml --project-directory $REMOTE up -d --build --wait"
ssh "$HOST" "curl -fsS http://127.0.0.1:8811/api/health" && echo " deployed"
