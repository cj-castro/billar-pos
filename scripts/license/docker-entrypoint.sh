#!/bin/sh
# Prepara git y Docker dentro del contenedor y luego ejecuta el comando.
# El token de GitHub se lee de /keys/github-token en el momento de usarlo.
# Nunca se imprime, no va en la imagen y no se escribe fuera del config de Docker del contenedor.
set -e

TOKEN_FILE=/keys/github-token
GH_USER=cj-castro

git config --global user.name "${GIT_USER_NAME:-billar-license}"
git config --global user.email "${GIT_USER_EMAIL:-billar-license@localhost}"

if [ "${BILLAR_LICENSE_TEST:-}" = "1" ]; then
    # Modo de prueba: datos desechables, remoto git local, publicación falsa, sin token.
    if [ ! -f "${BILLAR_LICENSE_KEY:-/keys/private.pem}" ]; then
        mkdir -p /tmp/test-keys
        export BILLAR_LICENSE_KEY=/tmp/test-keys/private.pem
        billar-license keygen >/dev/null
        python - <<'PY'
import sys
sys.path.insert(0, '/app/scripts/license')
from licadmin import service
with open('/tmp/test-keys/license_key.py', 'w') as f:
    f.write('PUBLIC_KEYS = [%r]\n' % service.pub_b64(service.load_private_key()))
PY
        export BILLAR_LICENSE_PUBLIC_KEYS_FILE=/tmp/test-keys/license_key.py
    fi
    if [ ! -d /data/.git ]; then
        git init -q -b main /data
        git init -q --bare -b main /data/remote.git
        git -C /data remote add origin /data/remote.git
        git -C /data config push.autoSetupRemote true
        printf 'remote.git/\n' > /data/.git/info/exclude
    fi
else
    if [ -s "$TOKEN_FILE" ] && [ "${BILLAR_LICENSE_DOCKER:-docker}" != "/bin/true" ]; then
        docker login ghcr.io -u "$GH_USER" --password-stdin < "$TOKEN_FILE" >/dev/null 2>&1 \
            || echo "AVISO: docker login a ghcr.io falló; publicar no va a funcionar." >&2
        git config --global credential.https://github.com.helper \
            '!f() { test "$1" = get || exit 0; echo username=cj-castro; printf "password=%s\n" "$(cat /keys/github-token)"; }; f'
    else
        if [ ! -s "$TOKEN_FILE" ]; then
            export BILLAR_LICENSE_TOKEN_MISSING=1  # la página lo muestra; el token no se lee
        fi
        echo "AVISO: no hay /keys/github-token; no se puede publicar ni respaldar por HTTPS." >&2
    fi
fi

exec "$@"
