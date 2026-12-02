# Imagen de la página de licencias (billar-license web). Contexto de construcción: la raíz del repo.
# Solo entran scripts/license/ y los dos archivos del backend que la herramienta lee
# (ver Dockerfile.dockerignore). Ningún secreto va dentro de la imagen.
FROM python:3.12-slim

ENV TZ=America/Mexico_City \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

# git (respaldo) y el cliente estático de Docker (publicar usa el docker del Mac por el socket).
# La descarga se verifica con sha256 (calculado una vez de download.docker.com; el sitio no lo publica).
# Si cambias la versión, cambia también las dos sumas. Si no coinciden, la construcción falla.
ARG DOCKER_CLI_VERSION=27.5.1
ARG DOCKER_CLI_SHA256_AARCH64=e6b53725a73763ab3f988c73f8772eaed429754c1a579db5ff11f21990fd1817
ARG DOCKER_CLI_SHA256_X86_64=4f798b3ee1e0140eab5bf30b0edc4e84f4cdb53255a429dc3bbae9524845d640
RUN apt-get update \
    && apt-get install -y --no-install-recommends git ca-certificates curl tzdata \
    && arch="$(uname -m)" \
    && case "$arch" in \
         aarch64) sha="$DOCKER_CLI_SHA256_AARCH64" ;; \
         x86_64) sha="$DOCKER_CLI_SHA256_X86_64" ;; \
         *) echo "Arquitectura no soportada: $arch" >&2; exit 1 ;; \
       esac \
    && curl -fsSL -o /tmp/docker.tgz "https://download.docker.com/linux/static/stable/${arch}/docker-${DOCKER_CLI_VERSION}.tgz" \
    && echo "${sha}  /tmp/docker.tgz" | sha256sum -c - \
    && tar -xzf /tmp/docker.tgz --strip-components=1 -C /usr/local/bin docker/docker \
    && rm -f /tmp/docker.tgz \
    && apt-get purge -y --auto-remove curl \
    && rm -rf /var/lib/apt/lists/* \
    && git config --system --add safe.directory /data

WORKDIR /app
COPY scripts/license/requirements.txt scripts/license/requirements.txt
RUN pip install -r scripts/license/requirements.txt

# Misma estructura que en el repo: <raíz>/scripts/license y <raíz>/backend/app/services
COPY scripts/license/ scripts/license/
COPY backend/app/services/license_core.py backend/app/services/license_key.py backend/app/services/
RUN printf '#!/bin/sh\nexec python /app/scripts/license/billar-license "$@"\n' > /usr/local/bin/billar-license \
    && chmod +x /usr/local/bin/billar-license scripts/license/docker-entrypoint.sh

EXPOSE 8765
ENTRYPOINT ["/app/scripts/license/docker-entrypoint.sh"]
CMD ["billar-license", "web", "--host", "0.0.0.0", "--port", "8765", "--no-browser"]
