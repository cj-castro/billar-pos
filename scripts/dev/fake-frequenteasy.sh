#!/usr/bin/env bash
# Start a fake frequenteasy INSIDE the POS backend container, for local trials.
# Development only: it keeps everything in memory and is never used at the bar.
# The image leaves out backend/app/dev/ (see backend/.dockerignore), so this
# script first copies that folder from the repo into the running container.
#
#   scripts/dev/fake-frequenteasy.sh            # start on 127.0.0.1:8099
#   scripts/dev/fake-frequenteasy.sh stop       # stop it
#
# Variables (all optional):
#   COMPOSE_FILE   compose file          (default: docker-compose.yml in the repo)
#   COMPOSE_PROJECT project name         (default: the compose default)
#   SERVICE        backend service name  (default: backend)
#   PORT, KEY      port and API key      (default: 8099, demo-key-frequenteasy)
#
# The fake listens on 127.0.0.1 inside the container, so in Configuración →
# Lealtad use the address http://127.0.0.1:8099 and the key printed below.
set -euo pipefail
cd "$(dirname "$0")/../.."

COMPOSE_FILE="${COMPOSE_FILE:-docker-compose.yml}"
SERVICE="${SERVICE:-backend}"
PORT="${PORT:-8099}"
KEY="${KEY:-demo-key-frequenteasy}"
dc=(docker compose -f "$COMPOSE_FILE")
[ -n "${COMPOSE_PROJECT:-}" ] && dc+=(-p "$COMPOSE_PROJECT")

if [ "${1:-}" = "stop" ]; then
  "${dc[@]}" exec -T "$SERVICE" python -c "
import os, signal
for p in os.listdir('/proc'):
    if p.isdigit() and int(p) != os.getpid():
        try:
            if b'app.dev.fake_frequenteasy' in open(f'/proc/{p}/cmdline','rb').read():
                os.kill(int(p), signal.SIGTERM); print('stopped', p)
        except OSError:
            pass"
  exit 0
fi

"${dc[@]}" cp backend/app/dev "$SERVICE":/app/app/
"${dc[@]}" exec -d "$SERVICE" python -m app.dev.fake_frequenteasy --port "$PORT" --api-key "$KEY"

# exec -d hides the output, so print the fixed demo data here.
cat <<MSG
Fake frequenteasy started in the '$SERVICE' container (demo only).
  Address : http://127.0.0.1:$PORT
  Key     : $KEY
  Rewards : demo-cerveza, demo-billar, demo-cuenta
  PINs    : 111111 (Ana, cerveza), 222222 (Luis, billar), 333333 (Marta, descuento), 444444 (Pedro, cerveza)
  Stop    : $0 stop   (or restart the container)
MSG
